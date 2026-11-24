from tools.start_local import docker_environment


def test_build_auth_receives_windows_proxy():
    env = docker_environment({"PATH": "test-path"}, {"http": "http://127.0.0.1:7890", "https": "http://127.0.0.1:7890"})
    assert env["HTTP_PROXY"] == env["HTTPS_PROXY"] == "http://127.0.0.1:7890"
    assert env["PATH"] == "test-path"


def test_explicit_terminal_proxy_is_preserved():
    parent = {"http_proxy": "http://127.0.0.1:8888", "HTTPS_PROXY": "http://127.0.0.1:9999", "NO_PROXY": "localhost,127.0.0.1"}
    env = docker_environment(parent, {"http": "http://127.0.0.1:7890", "https": "http://127.0.0.1:7890"})
    assert env["HTTP_PROXY"] == parent["http_proxy"]
    assert env["HTTPS_PROXY"] == parent["HTTPS_PROXY"]
    assert env["NO_PROXY"] == parent["NO_PROXY"]


def test_no_proxy_is_not_invented():
    assert docker_environment({"PATH": "test-path"}, {}) == {"PATH": "test-path"}
