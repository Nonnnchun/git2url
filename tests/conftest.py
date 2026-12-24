import pytest

from git2url.config import Config
from git2url.shell import CommandError
from git2url.store import Store

TOKEN = "unit-test-token-0123"


class FakeKube:
    """Records calls. Images listed in `broken` never become ready."""

    def __init__(self):
        self.deployed, self.removed, self.deleted = [], [], []
        self.broken, self.env = set(), {}

    def deploy(self, app, image, sha, deployment_id, log):
        self.deployed.append((app, image, deployment_id))
        if image in self.broken:
            raise CommandError("The app did not start.")

    def remove_workload(self, app):
        self.removed.append(app)

    def delete_app(self, app):
        self.deleted.append(app)

    def env_keys(self, app):
        return sorted(self.env.get(app, {}))

    def set_env(self, app, values):
        self.env[app] = values


@pytest.fixture
def config(tmp_path):
    return Config(token=TOKEN, data_dir=tmp_path)


@pytest.fixture
def store():
    return Store(":memory:")


@pytest.fixture
def kube():
    return FakeKube()
