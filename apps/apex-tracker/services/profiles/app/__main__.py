import os

import uvicorn

# On SIGTERM: stop accepting, finish in-flight requests (up to 10 s), close idle
# keep-alive connections, then exit. Pairs with the preStop delay in the Helm chart.

if __name__ == "__main__":
    uvicorn.run("app.main:app", host="0.0.0.0", port=int(os.environ.get("PORT", "8000")), workers=1, timeout_graceful_shutdown=10)
