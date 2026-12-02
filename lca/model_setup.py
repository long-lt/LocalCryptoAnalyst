"""Local runtime inventory and model-fit advice.

Hardware facts come from the OS (sysctl / nvidia-smi / psutil). Download sizes come from the
Ollama registry manifest, and architecture facts of installed models from Ollama `/api/show`.
When a fact cannot be read it is reported as unavailable instead of being guessed.
"""
import asyncio
import os
import platform
import shutil
import subprocess
import time
from pathlib import Path

import httpx
import psutil

GIB = 1024 ** 3
CONTEXT_TOKENS = 8192  # matches num_ctx used by lca.agents for Ollama requests
REGISTRY = "https://registry.ollama.ai/v2/library"
MANIFEST_ACCEPT = "application/vnd.docker.distribution.manifest.v2+json"
# Allowlist of model tags the advisor may suggest. Only names live here; sizes are fetched live.
CANDIDATES = ("qwen3:1.7b", "qwen3:4b", "qwen3:8b", "qwen3:14b", "qwen3.5:4b", "qwen3.5:9b",
              "gemma3:4b", "gemma3:12b", "llama3.1:8b")
OVERHEAD_GIB = 0.6        # runtime + compute graph allowance
WEIGHT_FACTOR = 1.05      # loaded weights are slightly larger than the GGUF blob
UNKNOWN_KV_RATIO = 0.25   # conservative KV allowance per 8k context when architecture is unknown
REGISTRY_TTL = 6 * 3600
_registry_cache: dict[str, tuple[float, dict]] = {}


def _run(cmd, timeout=3):
    try:
        return subprocess.check_output(cmd, text=True, timeout=timeout, stderr=subprocess.DEVNULL).strip()
    except (OSError, subprocess.SubprocessError):
        return None


def _apple_gpu(ram_gib):
    wired = _run(["sysctl", "-n", "iogpu.wired_limit_mb"])
    if wired and wired.isdigit() and int(wired) > 0:
        return {"kind": "apple_unified", "budget_gib": round(int(wired) / 1024, 1),
                "source": "sysctl iogpu.wired_limit_mb"}
    # macOS default Metal working-set limit: about 2/3 of RAM up to 36 GB, 3/4 above.
    share = 0.75 if ram_gib > 36 else 2 / 3
    return {"kind": "apple_unified", "budget_gib": round(ram_gib * share, 1),
            "source": "giới hạn Metal mặc định của macOS"}


def _nvidia_gpu():
    if not shutil.which("nvidia-smi"):
        return None
    out = _run(["nvidia-smi", "--query-gpu=name,memory.total,memory.free",
                "--format=csv,noheader,nounits"], timeout=5)
    if not out:
        return None
    cards = []
    for line in out.splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) == 3 and parts[1].replace(".", "").isdigit():
            cards.append({"name": parts[0], "total_gib": round(float(parts[1]) / 1024, 1),
                          "free_gib": round(float(parts[2]) / 1024, 1)})
    if not cards:
        return None
    return {"kind": "nvidia", "name": ", ".join(card["name"] for card in cards),
            "budget_gib": round(sum(card["total_gib"] for card in cards), 1),
            "free_gib": round(sum(card["free_gib"] for card in cards), 1), "source": "nvidia-smi"}


def hardware():
    system = platform.system()
    cpu = platform.processor() or platform.machine()
    if system == "Darwin":
        cpu = _run(["sysctl", "-n", "machdep.cpu.brand_string"]) or cpu
    memory = psutil.virtual_memory()
    ram_gib = round(memory.total / GIB, 1)
    storage = Path(os.environ.get("OLLAMA_MODELS") or Path.home() / ".ollama/models").expanduser()
    while not storage.exists() and storage != storage.parent:
        storage = storage.parent
    if system == "Darwin" and platform.machine() == "arm64":
        gpu = _apple_gpu(ram_gib)
    else:
        gpu = _nvidia_gpu() or {"kind": "cpu", "budget_gib": 0.0, "source": "không phát hiện GPU được hỗ trợ"}
    return {"cpu": cpu, "os": system, "cores": os.cpu_count(),
            "ram_gib": ram_gib, "available_gib": round(memory.available / GIB, 1),
            "disk_gib": round(shutil.disk_usage(storage).free / GIB, 1), "gpu": gpu}


def is_hybrid_attention(model_info):
    """Detect hybrid architectures (e.g. Qwen3.5 Gated DeltaNet + Attention) where standard KV math is inaccurate."""
    if not isinstance(model_info, dict):
        return False
    return any(
        ".ssm." in key or key.endswith(".full_attention_interval") or key.startswith("qwen35.")
        for key in model_info
    )


def kv_cache_bytes(model_info, context=CONTEXT_TOKENS):
    """Exact f16 KV-cache size from GGUF metadata returned by Ollama /api/show, or None."""
    if not isinstance(model_info, dict) or is_hybrid_attention(model_info):
        return None
    def pick(suffix):
        for key, value in model_info.items():
            if key.endswith(suffix):
                return max(value) if isinstance(value, list) and value else value
        return None
    layers, kv_heads = pick(".block_count"), pick(".attention.head_count_kv")
    key_len, value_len = pick(".attention.key_length"), pick(".attention.value_length")
    if key_len is None or value_len is None:
        embedding, heads = pick(".embedding_length"), pick(".attention.head_count")
        if isinstance(embedding, int) and isinstance(heads, int) and heads:
            key_len = value_len = embedding // heads
    values = (layers, kv_heads, key_len, value_len)
    if not all(isinstance(v, int) and v > 0 for v in values):
        return None
    return layers * kv_heads * (key_len + value_len) * context * 2


def estimate_need(weights_bytes, kv_bytes=None, context=CONTEXT_TOKENS):
    estimated = kv_bytes is None
    if estimated:
        kv_bytes = weights_bytes * UNKNOWN_KV_RATIO * context / 8192
    need = (weights_bytes * WEIGHT_FACTOR + kv_bytes) / GIB + OVERHEAD_GIB
    return {"need_gib": round(need, 1), "kv_gib": round(kv_bytes / GIB, 2), "kv_estimated": estimated}


def classify(need_gib, machine):
    """fit_gpu: chạy hoàn toàn trên GPU/unified; slow: phải dùng CPU một phần; insufficient: thiếu RAM."""
    budget = machine.get("gpu", {}).get("budget_gib") or 0
    if budget and need_gib <= budget * 0.9:
        return "fit_gpu"
    if need_gib <= machine["ram_gib"] * 0.75:
        return "slow"
    return "insufficient"


def recommendations(machine, installed, catalog):
    """catalog: {tag: registry info}. Returns fit-ranked suggestions for models not installed."""
    rank = {"fit_gpu": 0, "slow": 1}
    found = []
    for tag, info in catalog.items():
        if tag in installed or info.get("status") != "ok":
            continue
        download_gib = info["download_bytes"] / GIB
        if machine["disk_gib"] < download_gib + 2:
            continue
        need = estimate_need(info["download_bytes"])
        fit = classify(need["need_gib"], machine)
        if fit == "insufficient":
            continue
        found.append({"model": tag, "download_gb": round(info["download_bytes"] / 1e9, 2),
                      "parameter_size": info.get("parameter_size"), "quantization": info.get("quantization"),
                      "fit": fit, **need})
    return sorted(found, key=lambda item: (rank[item["fit"]], -item["need_gib"]))


async def registry_info(http, tag):
    cached = _registry_cache.get(tag)
    if cached and time.monotonic() - cached[0] < REGISTRY_TTL:
        return cached[1]
    name, _, version = tag.partition(":")
    try:
        response = await http.get(f"{REGISTRY}/{name}/manifests/{version or 'latest'}",
                                  headers={"Accept": MANIFEST_ACCEPT}, timeout=10)
        response.raise_for_status()
        manifest = response.json()
        layers = manifest["layers"]
        info = {"status": "ok", "download_bytes": sum(int(layer["size"]) for layer in layers)}
        config = manifest.get("config", {}).get("digest")
        if config:
            blob = await http.get(f"{REGISTRY}/{name}/blobs/{config}", timeout=10, follow_redirects=True)
            if blob.status_code == 200:
                meta = blob.json()
                info.update(parameter_size=meta.get("model_type"), quantization=meta.get("file_type"))
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        return {"status": "unavailable", "error": type(exc).__name__}
    _registry_cache[tag] = (time.monotonic(), info)
    return info


async def catalog(http, tags=CANDIDATES):
    results = await asyncio.gather(*(registry_info(http, tag) for tag in tags))
    return dict(zip(tags, results))


async def installed_details(http, url, names, machine):
    async def one(name):
        try:
            response = await http.post(url + "/api/show", json={"model": name}, timeout=10)
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError, TypeError):
            return {"model": name, "status": "unavailable"}
        details = data.get("details") or {}
        size = await _blob_size(http, url, name)
        if size is None:
            return {"model": name, "status": "unavailable", "parameter_size": details.get("parameter_size"),
                    "quantization": details.get("quantization_level")}
        model_info = data.get("model_info")
        need = estimate_need(size, kv_cache_bytes(model_info))
        return {"model": name, "status": "ok", "parameter_size": details.get("parameter_size"),
                "quantization": details.get("quantization_level"), "size_gb": round(size / 1e9, 2),
                "hybrid_attention": is_hybrid_attention(model_info),
                "fit": classify(need["need_gib"], machine), **need}
    return list(await asyncio.gather(*(one(name) for name in names)))


async def ollama_capabilities(http, url, name):
    """Inspect model capabilities (including thinking support) via Ollama /api/show."""
    try:
        response = await http.post(url + "/api/show", json={"model": name}, timeout=10)
        response.raise_for_status()
        data = response.json()
    except (httpx.HTTPError, ValueError, TypeError):
        return {"status": "unavailable", "capabilities": [], "supports_thinking": None}
    caps = data.get("capabilities") if isinstance(data.get("capabilities"), list) else []
    details = data.get("details") or {}
    return {
        "status": "ok",
        "capabilities": caps,
        "supports_thinking": "thinking" in caps if caps else None,
        "parameter_size": details.get("parameter_size"),
        "quantization": details.get("quantization_level"),
        "hybrid_attention": is_hybrid_attention(data.get("model_info")),
    }


async def ollama_runtime_vram(http, url, model_name=None):
    """Read live loaded-model memory footprint from Ollama /api/ps and nvidia-smi when available."""
    loaded = []
    try:
        response = await http.get(url + "/api/ps", timeout=5)
        response.raise_for_status()
        for item in response.json().get("models") or []:
            if not isinstance(item, dict):
                continue
            name = item.get("name") or item.get("model")
            if model_name and name != model_name:
                continue
            size = item.get("size")
            size_vram = item.get("size_vram")
            loaded.append({
                "model": name,
                "size_gib": round(size / GIB, 2) if isinstance(size, int) else None,
                "vram_gib": round(size_vram / GIB, 2) if isinstance(size_vram, int) else None,
                "context_length": item.get("context_length"),
            })
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        loaded = []
    return {"ollama_ps": loaded, "nvidia": _nvidia_gpu()}


async def _blob_size(http, url, name):
    try:
        response = await http.get(url + "/api/tags", timeout=5)
        response.raise_for_status()
        for item in response.json()["models"]:
            if item.get("name") == name and isinstance(item.get("size"), int):
                return item["size"]
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        pass
    return None


async def installed_models(http, url):
    try:
        response = await http.get(url + "/api/tags", timeout=5)
        response.raise_for_status()
        items = response.json()["models"]
        if not isinstance(items, list):
            raise ValueError
        return [item["name"] for item in items if isinstance(item, dict) and isinstance(item.get("name"), str)
                and not item.get("remote_model") and not item.get("remote_host") and not item["name"].endswith(":cloud")]
    except (httpx.HTTPError, KeyError, ValueError, TypeError) as exc:
        raise ValueError("Không đọc được danh sách model. Kiểm tra Ollama đang chạy và địa chỉ kết nối.") from exc
