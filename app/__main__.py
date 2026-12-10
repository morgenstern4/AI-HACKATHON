"""Start the server: `python -m app`. Reads PORT from the environment (default 8000)."""
import os

import uvicorn

if __name__ == "__main__":
    uvicorn.run("app.main:app", host="0.0.0.0", port=int(os.environ.get("PORT", "8000")),
                workers=1, timeout_keep_alive=75)
