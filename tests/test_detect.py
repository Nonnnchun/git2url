import pytest

from git2url.detect import UnknownStack, detect


def repo(tmp_path, **files):
    for name, text in files.items():
        (tmp_path / name.replace("__", ".")).write_text(text)
    return tmp_path


def test_own_dockerfile_wins(tmp_path):
    plan = detect(repo(tmp_path, Dockerfile="FROM x", requirements__txt="", main__py=""))
    assert (plan.stack, plan.dockerfile) == ("dockerfile", None)


def test_python_starts_main(tmp_path):
    plan = detect(repo(tmp_path, requirements__txt="", main__py=""))
    assert plan.stack == "python"
    assert 'CMD ["sh", "-c", "python main.py"]' in plan.dockerfile


def test_procfile_beats_the_default(tmp_path):
    procfile = "worker: x\nweb: gunicorn app:app --bind 0.0.0.0:$PORT\n"
    plan = detect(repo(tmp_path, requirements__txt="", main__py="", Procfile=procfile))
    assert "gunicorn app:app" in plan.dockerfile


def test_procfile_cannot_add_docker_instructions(tmp_path):
    plan = detect(repo(tmp_path, requirements__txt="", Procfile='web: x"]\\\nRUN evil'))
    assert plan.dockerfile.splitlines()[-1] == 'CMD ["sh", "-c", "x\\"]\\\\"]'
    assert "RUN evil" not in plan.dockerfile


@pytest.mark.parametrize(("lock", "install"), [(True, "npm ci"), (False, "npm install")])
def test_node_uses_the_lockfile_when_there_is_one(tmp_path, lock, install):
    files = {"package__json": '{"scripts": {"start": "node x"}}'}
    if lock:
        files["package-lock__json"] = "{}"
    assert f"RUN {install}\n" in detect(repo(tmp_path, **files)).dockerfile


def test_static_site(tmp_path):
    assert detect(repo(tmp_path, index__html="")).stack == "static"


@pytest.mark.parametrize(
    ("files", "hint"),
    [
        ({}, "Dockerfile"),
        ({"requirements__txt": ""}, "Procfile"),
        ({"package__json": "{}"}, "start"),
        ({"package__json": "[]"}, "not valid"),
        ({"package__json": "{"}, "not valid"),
    ],
)
def test_errors_say_what_to_add(tmp_path, files, hint):
    with pytest.raises(UnknownStack, match=hint):
        detect(repo(tmp_path, **files))


def test_symlink_out_of_the_repo_is_ignored(tmp_path):
    secret = tmp_path / "secret"
    secret.write_text("web: leaked")
    inside = tmp_path / "repo"
    inside.mkdir()
    (inside / "Procfile").symlink_to(secret)
    (inside / "index.html").write_text("")
    assert detect(inside).stack == "static"
