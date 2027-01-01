import os
import subprocess

from deployz.git import Git


def test_gitlab_token_is_only_sent_to_gitlab(tmp_path):
    # Without the machine's configuration: CI runners set their own http.extraHeader, for example.
    env = dict(Git([("https://gitlab.example.com", "tok", None), ("https://git.example.com", "other", None)], False)._env(),
               GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

    def header(url):
        return subprocess.run(["git", "config", "--get-urlmatch", "http.extraHeader", url], env=env, cwd=tmp_path,
                              capture_output=True, text=True).stdout

    assert header("https://gitlab.example.com/a/b.git").startswith("Authorization: Basic ")
    assert header("https://gitlab.example.com.evil.test/a/b.git") == ""
    assert header("https://github.com/a/b.git") == ""
    second = header("https://git.example.com/a/b.git")
    assert second.startswith("Authorization: Basic ") and second != header("https://gitlab.example.com/a/b.git")


def test_internal_address_is_used_and_only_it_gets_the_token():
    env = Git([("https://git.example.com", "tok", "http://forgejo:3000")], False)._env()
    config = {env[f"GIT_CONFIG_KEY_{i}"]: env[f"GIT_CONFIG_VALUE_{i}"] for i in range(int(env["GIT_CONFIG_COUNT"]))}
    assert config["url.http://forgejo:3000/.insteadOf"] == "https://git.example.com/"
    assert [k for k in config if k.endswith("extraHeader")] == ["http.http://forgejo:3000/.extraHeader"]
