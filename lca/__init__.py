from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("local-crypto-analyst")
except PackageNotFoundError:
    __version__ = "0.4.0"
