"""The plugin files the hot paths read, kept in memory (core/plugin_cache.py).

On the network disk one open of registry.json, a plugin's covey-plugin.json or its config took 7.8-43 s, and every model
label, every look of the web page and every topic it built asked for the ACP agents and the 代答 sender again: once two
plugins were installed, the page's quick look, touch and pass were left behind on these reads, and a message sent on the page
reached it 53 s later. What is built from those files is now kept while they stay (a stat at each use, never an open), built
again at the next use once one of them changed, whoever wrote it, and never shared between two data homes.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from covey.app.proxy import owner_send
from covey.core import acp_agents, app_manifest, plugin_cache, plugin_inject, plugin_manifest, plugin_store, providers


def manifest(plugin_id, contributes, **extra) -> dict:
    return {
        "manifest_version": 1,
        "id": plugin_id,
        "name": f"测试插件 {plugin_id}",
        "version": "1.0.0",
        "description": "插件文件缓存的测试插件",
        "publisher": "covey-test",
        "homepage": f"https://example.com/plugins/{plugin_id}",
        "license": "MIT",
        "official_protocol": True,
        "risk_notice": "",
        "engines": {"covey": ">=0.1.0", "plugin_protocol": 1},
        "contributes": contributes,
        "permissions": {"network_hosts": [], "local_data": False, "connections": [], "write_confirmation": "confirm_always",
                        "risk_level": "low", "summary": ["测试"]},
        **extra,
    }


def acp_manifest(plugin_id="acme-agent", agent="acme") -> dict:
    return manifest(plugin_id, {"acp_agent": {"id": agent, "display": agent.title(), "entry": "bridge.py",
                                              "env_from_config": {"ACME_URL": "endpoint"}, "agent_dirs": [f".{agent}-home"]}},
                    configuration={"type": "object", "properties": {"endpoint": {"type": "string", "default": "http://127.0.0.1:1"}}})


SENDER = manifest("demo-conn", {"connector": {"id": "demo-conn", "capabilities": ["status", "write_actions"],
                                              "connection_provider": "demo-prov", "write_actions": ["proxy_send"]}},
                  runtime={"kind": "python_venv", "entry": ["run.py"], "activation": "on_startup"})


def install(paths, doc, files=(), config=None) -> Path:
    """An installed, enabled plugin as the market leaves it: its version folder, then its registry entry."""
    plugin_store.ensure_layout(paths)
    version_dir = paths.plugin_version_dir(doc["id"], doc["version"])
    version_dir.mkdir(parents=True, exist_ok=True)
    (version_dir / plugin_manifest.MANIFEST_FILENAME).write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    for name in files:
        (version_dir / name).write_text("print('ok')\n", encoding="utf-8")
    plugin_store.upsert_installed(paths, doc["id"], {"id": doc["id"], "name": doc["name"], "current_version": doc["version"],
                                                    "enabled": True})
    if config is not None:
        plugin_store.write_config(paths, doc["id"], config)
    return version_dir


def replace_behind(path: Path, change) -> None:
    """Another process's write of a JSON file (the command line, a task runner): a new file renamed over it, no ``changed``."""
    data = json.loads(path.read_text(encoding="utf-8"))
    change(data)
    tmp = path.with_name(path.name + ".other")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=4), encoding="utf-8")
    os.replace(tmp, path)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.data_home = self.root / "data"
        self.paths = plugin_store.resolve_paths(data_home=self.data_home, state_dir=self.root / "state")
        env = mock.patch.dict(os.environ, {"COVEY_DATA_HOME": str(self.data_home), "COVEY_EXTENSIONS": ""})
        env.start()
        self.addCleanup(env.stop)
        acp_agents.configure(None)
        self.addCleanup(acp_agents.configure, None)
        self.addCleanup(plugin_cache.changed)

    def reads(self) -> list:
        """The names of the plugin files read (pathlib's read_bytes and read_text) from now on."""
        seen, root = [], str(self.root)
        real_bytes, real_text = Path.read_bytes, Path.read_text

        def read_bytes(path):
            if str(path).startswith(root):
                seen.append(Path(path).name)
            return real_bytes(path)

        def read_text(path, *args, **kwargs):
            if str(path).startswith(root):
                seen.append(Path(path).name)
            return real_text(path, *args, **kwargs)

        for name, fake in (("read_bytes", read_bytes), ("read_text", read_text)):
            patch = mock.patch.object(Path, name, fake)
            patch.start()
            self.addCleanup(patch.stop)
        return seen


class KeptWhileTheFilesStay(Base):
    def test_the_agents_the_model_labels_and_the_artifacts_ask_for_are_read_once(self):
        install(self.paths, acp_manifest(), ["bridge.py"], config={"endpoint": "http://127.0.0.1:9"})
        first = acp_agents.plugin_agents(self.paths)
        self.assertEqual(dict(first["acme"].env), {"ACME_URL": "http://127.0.0.1:9"})
        providers.provider_of("acp", "acme/m1")  # The default data home's (COVEY_DATA_HOME): a key of its own.
        acp_agents.agent_dirs()
        seen = self.reads()
        for _ in range(50):  # A model menu of 50 rows (app/launch_models.py available_models), each asking for the agents.
            self.assertEqual(providers.provider_of("acp", "acme/m1").key, "acme")
            self.assertIn(".acme-home", acp_agents.agent_dirs())
            self.assertEqual(acp_agents.plugin_agents(self.paths), first)
        self.assertEqual(seen, [])

    def test_the_proxy_sender_every_topic_asks_for_is_read_once(self):
        state_dir = self.root / "state"
        paths = plugin_store.resolve_paths(data_home=state_dir.parent, state_dir=state_dir)
        install(paths, SENDER, ["run.py"])
        with mock.patch("covey.core.extensions.hook", return_value=None), \
                mock.patch.dict(os.environ, {"COVEY_DATA_HOME": ""}):
            self.assertEqual(app_manifest.find_proxy_plugin(state_dir)[0], "demo-conn")
            seen = self.reads()
            for _ in range(50):  # Every topic a look builds (app/web/web_collect.py later_of).
                self.assertTrue(owner_send.enabled(state_dir))
            self.assertEqual(seen, [])
            plugin_store.set_enabled(paths, "demo-conn", False)
            self.assertIsNone(app_manifest.find_proxy_plugin(state_dir))  # At once after this process's write.
            self.assertFalse(owner_send.enabled(state_dir))

    def test_the_slash_commands_and_app_check_ask_the_same_kept_sender(self):
        """core/app_manifest.py proxy_sender (the slash commands, the app's menu check) asks for the 代答 sender through the
        same kept value: no plugin file read again while they stay, a disable seen at once."""
        state_dir = self.root / "state"
        paths = plugin_store.resolve_paths(data_home=state_dir.parent, state_dir=state_dir)
        install(paths, SENDER, ["run.py"])
        with mock.patch("covey.core.extensions.manifests", return_value=()), \
                mock.patch.dict(os.environ, {"COVEY_DATA_HOME": ""}):
            self.assertTrue(app_manifest.proxy_sender(state_dir))
            seen = self.reads()
            for _ in range(50):
                self.assertTrue(app_manifest.proxy_sender(state_dir))
            self.assertEqual(seen, [])
            plugin_store.set_enabled(paths, "demo-conn", False)
            self.assertFalse(app_manifest.proxy_sender(state_dir))


    def test_a_turns_plugin_entries_are_read_once_and_handed_out_as_copies(self):
        install(self.paths, acp_manifest(), ["bridge.py"])
        view = plugin_inject.PluginStaticView(self.paths)
        record, version_dir, found = view.enabled_entries()[0]
        record["enabled"] = False  # A caller's change stays its own.
        seen = self.reads()
        again = view.enabled_entries()
        self.assertEqual(seen, [])
        self.assertTrue(again[0][0]["enabled"])
        self.assertEqual((again[0][1], again[0][2]), (version_dir, found))
        registry = plugin_store.read_registry(self.paths)
        registry["acme-agent"]["enabled"] = False
        self.assertTrue(plugin_store.read_registry(self.paths)["acme-agent"]["enabled"])


class PluginPathsKept(Base):
    def test_a_state_folders_paths_are_resolved_once_and_never_shared(self):
        """Every topic a web page look builds asks for its state folder's plugin paths: resolved the first time only, while
        another state folder or COVEY_DATA_HOME setting (a test's temporary ones) is resolved on its own."""
        one, two = self.root / "one" / "state", self.root / "two" / "state"
        with mock.patch.dict(os.environ, {"COVEY_DATA_HOME": ""}):
            first = app_manifest.plugin_paths_for(one)
            resolved = []
            real_resolve = Path.resolve

            def resolve(path, *args, **kwargs):
                resolved.append(str(path))
                return real_resolve(path, *args, **kwargs)

            with mock.patch.object(Path, "resolve", resolve):
                for _ in range(50):
                    self.assertEqual(app_manifest.plugin_paths_for(one), first)
                    self.assertEqual(app_manifest.plugin_paths_for(str(one)), first)
            self.assertEqual(resolved, [])
            self.assertEqual((first.data_home, first.state_dir), (self.root / "one", one))
            other = app_manifest.plugin_paths_for(two)
            self.assertEqual((other.data_home, other.state_dir), (self.root / "two", two))
        own = self.root / "own-home"
        with mock.patch.dict(os.environ, {"COVEY_DATA_HOME": str(own)}):
            self.assertEqual(app_manifest.plugin_paths_for(one).data_home, own)
        with mock.patch.dict(os.environ, {"COVEY_DATA_HOME": ""}):
            self.assertEqual(app_manifest.plugin_paths_for(one).data_home, self.root / "one")
            for folder in (self.root / "one", self.root / "two"):  # A relative state folder follows the working directory.
                with mock.patch.object(os, "getcwd", return_value=str(folder)):
                    self.assertEqual(app_manifest.plugin_paths_for("state").state_dir, folder / "state")


class BuiltAgainWhenAFileChanges(Base):
    def test_this_processs_writes_are_seen_at_once(self):
        install(self.paths, acp_manifest(), ["bridge.py"], config={"endpoint": "http://127.0.0.1:9"})
        self.assertIn("acme", acp_agents.plugin_agents(self.paths))
        seen = self.reads()
        acp_agents.plugin_agents(self.paths)
        self.assertEqual(seen, [])
        plugin_store.write_config(self.paths, "acme-agent", {"endpoint": "http://127.0.0.1:7"})
        self.assertEqual(dict(acp_agents.plugin_agents(self.paths)["acme"].env), {"ACME_URL": "http://127.0.0.1:7"})
        plugin_store.set_enabled(self.paths, "acme-agent", False)
        self.assertEqual(acp_agents.plugin_agents(self.paths), {})
        plugin_store.set_enabled(self.paths, "acme-agent", True)
        self.assertIn("acme", acp_agents.plugin_agents(self.paths))
        plugin_store.delete_config(self.paths, "acme-agent")
        self.assertEqual(dict(acp_agents.plugin_agents(self.paths)["acme"].env), {"ACME_URL": "http://127.0.0.1:1"})
        plugin_store.remove_installed(self.paths, "acme-agent")
        self.assertEqual(acp_agents.plugin_agents(self.paths), {})
        self.assertNotIn(".acme-home", acp_agents.agent_dirs(self.paths))

    def test_another_processs_write_is_seen_at_the_next_use(self):
        install(self.paths, acp_manifest(), ["bridge.py"])
        self.assertIn("acme", acp_agents.plugin_agents(self.paths))
        # The command line turns it off: this process stats registry.json itself (the plugin supervisor's tick, the settings
        # page's sources) and asks for the agents at once. Not a value from before the write, with the new stamp kept beside it.
        before = plugin_cache.stamp_of(self.paths.registry_file)
        replace_behind(self.paths.registry_file, lambda data: data["plugins"]["acme-agent"].update(enabled=False))
        self.assertNotEqual(plugin_cache.stamp_of(self.paths.registry_file), before)
        self.assertEqual(acp_agents.plugin_agents(self.paths), {})
        self.assertIn(".acme-home", acp_agents.agent_dirs(self.paths))  # Installed, on or off: its folder is still an agent's.
        replace_behind(self.paths.registry_file, lambda data: data["plugins"]["acme-agent"].update(enabled=True))
        self.assertEqual(acp_agents.plugin_agents(self.paths)["acme"].title, "Acme")
        # A manifest edited by hand, a config another process saved: their stamps too.
        version_dir = self.paths.plugin_version_dir("acme-agent", "1.0.0")
        replace_behind(version_dir / plugin_manifest.MANIFEST_FILENAME,
                       lambda data: data["contributes"]["acp_agent"].update(display="Acme Two"))
        self.assertEqual(acp_agents.plugin_agents(self.paths)["acme"].title, "Acme Two")
        plugin_store.write_config(self.paths, "acme-agent", {"endpoint": "http://127.0.0.1:9"})
        replace_behind(self.paths.plugin_config_file("acme-agent"), lambda data: data.update(endpoint="http://127.0.0.1:5"))
        self.assertEqual(dict(acp_agents.plugin_agents(self.paths)["acme"].env), {"ACME_URL": "http://127.0.0.1:5"})

    def test_a_failed_manifest_read_is_not_kept(self):
        install(self.paths, acp_manifest(), ["bridge.py"])
        real = Path.read_bytes

        def refused(path):
            if path.name == plugin_manifest.MANIFEST_FILENAME:
                raise OSError(5, "Input/output error")
            return real(path)

        with mock.patch.object(Path, "read_bytes", refused), self.assertLogs("covey.core.acp_agents", "WARNING"):
            self.assertEqual(acp_agents.plugin_agents(self.paths), {})
        self.assertIn("acme", acp_agents.plugin_agents(self.paths))  # The file did not change; read again all the same.

    def test_a_failed_registry_read_is_not_kept(self):
        """registry.json is stat'ed (``present``) before it is read: the failed read's UNREAD wins over that stamp, so the empty
        list a passing disk error gave is not kept until the registry next changes."""
        install(self.paths, acp_manifest(), ["bridge.py"])
        real = Path.read_bytes

        def refused(path):
            if path.name == "registry.json":
                raise OSError(5, "Input/output error")
            return real(path)

        with mock.patch.object(Path, "read_bytes", refused):
            self.assertEqual(acp_agents.plugin_agents(self.paths), {})
            self.assertEqual(acp_agents.agent_dirs(self.paths), set())
        self.assertIn("acme", acp_agents.plugin_agents(self.paths))
        self.assertIn(".acme-home", acp_agents.agent_dirs(self.paths))
        self.assertTrue(plugin_store.read_registry(self.paths)["acme-agent"]["enabled"])


class SharedSafely(Base):
    def test_two_data_homes_never_share_what_is_kept(self):
        install(self.paths, acp_manifest(), ["bridge.py"])
        other = plugin_store.resolve_paths(data_home=self.root / "other", state_dir=self.root / "other-state")
        install(other, acp_manifest("beta-agent", "beta"), ["bridge.py"])
        for _ in range(2):  # Built, then kept: each its own.
            self.assertEqual(set(acp_agents.plugin_agents(self.paths)), {"acme"})
            self.assertEqual(set(acp_agents.plugin_agents(other)), {"beta"})
            self.assertIn(".acme-home", acp_agents.agent_dirs(self.paths))
            self.assertNotIn(".acme-home", acp_agents.agent_dirs(other))
        seen = self.reads()
        acp_agents.plugin_agents(self.paths)
        acp_agents.plugin_agents(other)
        self.assertEqual(seen, [])

    def test_a_value_built_from_before_a_write_is_never_handed_out_after_it(self):
        install(self.paths, acp_manifest(), ["bridge.py"])
        plugin_cache.changed()
        read, go, real, got = threading.Event(), threading.Event(), plugin_store.installed_manifest, []

        def slow(version_dir):
            found = real(version_dir)  # The registry said enabled.
            if threading.current_thread() is not threading.main_thread():
                read.set()
                go.wait(10)
            return found

        with mock.patch.object(plugin_store, "installed_manifest", slow):
            thread = threading.Thread(target=lambda: got.append(acp_agents.plugin_agents(self.paths)), daemon=True)
            thread.start()
            self.assertTrue(read.wait(5))
            plugin_store.set_enabled(self.paths, "acme-agent", False)  # Written while that build was under way.
            go.set()
            thread.join(5)
        self.assertIn("acme", got[0])  # The build's own caller gets what it read,
        self.assertEqual(acp_agents.plugin_agents(self.paths), {})  # the next one what is there now.

    def test_threads_asking_while_the_plugin_is_switched_end_with_what_is_there(self):
        install(self.paths, acp_manifest(), ["bridge.py"])
        errors, stop = [], threading.Event()

        def ask():
            while not stop.is_set():
                try:
                    acp_agents.plugin_agents(self.paths)
                    acp_agents.agent_dirs(self.paths)
                except Exception as exc:  # noqa: BLE001 - collected for the assertion
                    errors.append(exc)

        threads = [threading.Thread(target=ask, daemon=True) for _ in range(6)]
        for thread in threads:
            thread.start()
        for enabled in (False, True, False, True, False):
            plugin_store.set_enabled(self.paths, "acme-agent", enabled)
        stop.set()
        for thread in threads:
            thread.join(5)
        self.assertEqual(errors, [])
        self.assertEqual(acp_agents.plugin_agents(self.paths), {})


if __name__ == "__main__":
    unittest.main()
