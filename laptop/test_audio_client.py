import struct
import unittest

from laptop import audio_client


class AudioSampleMetricTests(unittest.TestCase):
    def test_silence_is_reported_as_zero_energy(self):
        self.assertEqual(audio_client._sample_metrics(b"\0\0" * 4, 2), (0.0, 0))

    def test_pcm_energy_and_peak_are_measured(self):
        rms, peak = audio_client._sample_metrics(
            struct.pack("<hhhh", 3, 4, -3, -4),
            2,
        )
        self.assertAlmostEqual(rms, (12.5 ** 0.5))
        self.assertEqual(peak, 4)


if __name__ == "__main__":
    unittest.main()
