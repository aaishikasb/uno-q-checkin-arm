import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('patch_rpclite', ROOT / 'tools/patch_rpclite.py')
patch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(patch)


class DispatchPatchTests(unittest.TestCase):
    def test_verified_patch_idempotency_restore_and_reject_unknown(self):
        original = (ROOT / 'tests/fixtures/rpclite-0.3.1-server.h').read_bytes()
        with tempfile.TemporaryDirectory() as directory:
            header = Path(directory) / 'server.h'
            header.write_bytes(original)
            self.assertTrue(patch.repair(header))
            self.assertFalse(patch.repair(header))
            self.assertIn(patch.NEW, header.read_bytes())
            self.assertTrue(patch.repair(header, restore=True))
            self.assertEqual(header.read_bytes(), original)
            header.write_bytes(original + b'changed')
            with self.assertRaises(ValueError):
                patch.repair(header)

    def test_actual_filter_isolates_tags_and_preserves_unknown_errors(self):
        source = r'''
#include <cassert>
#include <string>
struct Dispatcher {
 bool isBound(const std::string& method) { return method != "unknown"; }
 bool hasTag(const std::string& method, const std::string& tag) {
  return (method == "safe" && tag == "__safe__") || (method == "normal" && tag.empty());
 }
} dispatcher;
bool consume(std::string method, std::string tag) {
FILTER
 return true;
}
int main() {
 assert(!consume("safe", ""));
 assert(consume("safe", "__safe__"));
 assert(consume("normal", ""));
 assert(!consume("normal", "__safe__"));
 assert(consume("unknown", ""));
 assert(!consume("unknown", "__safe__"));
}
'''.replace('FILTER', patch.NEW.decode())
        with tempfile.TemporaryDirectory() as directory:
            cpp = Path(directory) / 'filter.cpp'
            binary = Path(directory) / 'filter'
            cpp.write_text(source)
            subprocess.run(['c++', '-std=c++17', '-fsanitize=undefined', str(cpp), '-o', str(binary)], check=True)
            subprocess.run([str(binary)], check=True)
