import os

import uvicorn
from dotenv import load_dotenv


if __name__ == "__main__":
    load_dotenv(".env")
    uvicorn.run("monitor.app:app", host=os.environ.get("HOST") or "127.0.0.1",
                port=int(os.environ.get("PORT") or "8000"))
