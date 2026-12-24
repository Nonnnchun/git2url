"""python -m git2url"""

import uvicorn

from .api import create_app
from .config import Config
from .kube import Kube
from .pipeline import Pipeline
from .store import Store


def main() -> None:
    config = Config.from_env()
    config.data_dir.mkdir(parents=True, exist_ok=True)
    store = Store(config.data_dir / "git2url.db")
    kube = Kube(config)
    app = create_app(config, store, kube, Pipeline(store, kube, config))
    print(f"\n  Open http://localhost:8000/#token={config.token}\n", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=8000, access_log=False)


if __name__ == "__main__":
    main()
