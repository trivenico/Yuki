import unittest
from unittest.mock import patch

from benchmarks.bench_pcap_guard import fixture
from defense.network.pcap import reader


class PcapBenchmarkFixtureTests(unittest.TestCase):
    def test_fixture_snaplen_matches_packet_size_above_legacy_default(self):
        payload = fixture(packet_count=1, packet_size=65_536)
        with patch.object(reader, "_rust_parse_pcap", None):
            capture = reader.parse_pcap(payload)
        self.assertEqual(capture.snaplen, 65_536)
        self.assertEqual(capture.packets[0].captured_length, 65_536)

    def test_fixture_rejects_aggregate_capture_over_file_limit_before_allocation(self):
        with self.assertRaisesRegex(ValueError, "file-size limit"):
            fixture(packet_count=256, packet_size=262_144)


if __name__ == "__main__":
    unittest.main()
