"""Only use local dummy settings. No connections or credentials."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ls-research-rubric/scripts'))
import pilot_endpoints as config


class Configuration(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        guard = patch.object(config, 'PRIVATE', self.root)
        guard.start()
        self.addCleanup(guard.stop)
        config.endpoints.cache_clear()
        self.addCleanup(config.endpoints.cache_clear)
        self.file = self.root / 'endpoints.json'
        self.data = dict(gateway='https://models.example.invalid', mcp='https://docs.example.invalid/v1/mcp')

    def save(self, **changes):
        self.file.write_text(json.dumps({**self.data, **changes}), encoding='utf8')
        self.file.chmod(0o600)

    def test_valid_and_pinned(self):
        self.save()
        hosts = ('models.example.invalid', 'docs.example.invalid', '/v1/mcp')
        self.assertEqual(config.endpoints(), hosts)
        self.save(mcp='https://change.example.invalid/service')
        self.assertEqual(config.endpoints(), hosts)

    def test_reject_unsafe_and_missing(self):
        with self.assertRaises(ValueError):
            config.endpoints()
        for value in ['http://docs.example.invalid/mcp', 'https://docs.example.invalid/mcp?q=x',
                      'https://user@host.example.invalid/mcp', 'https://models.example.invalid/mcp',
                      'https://docs.example.invalid/../mcp', 'https://127.0.0.1/mcp']:
            self.save(mcp=value)
            with self.assertRaises(ValueError):
                config.endpoints()
        self.save()
        self.file.chmod(0o644)
        with self.assertRaises(ValueError):
            config.endpoints()
        other = self.root / 'other'
        self.file.rename(other)
        other.chmod(0o600)
        self.file.symlink_to(other)
        with self.assertRaises(ValueError):
            config.endpoints()
