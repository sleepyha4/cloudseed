import io
import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import downloader


class DownloaderTests(unittest.TestCase):
    def test_only_soundcloud_hosts_and_track_paths(self):
        good = [
            'https://soundcloud.com/artist/track-name',
            'https://www.soundcloud.com/artist/sets/playlist?secret_token=abc',
            'https://on.soundcloud.com/abcdef',
        ]
        for url in good:
            with self.subTest(url=url):
                self.assertTrue(downloader.normalise_soundcloud_url(url).startswith('https://'))
        bad = [
            'https://soundcloud.com.attacker.net/artist/track',
            'http://localhost/artist/track',
            'https://user:pass@soundcloud.com/artist/track',
            'https://soundcloud.com:8080/artist/track',
            'file:///etc/passwd',
            'https://open.spotify.com/track/123',
            'https://soundcloud.com/you',
        ]
        for url in bad:
            with self.subTest(url=url), self.assertRaises(downloader.DownloadError):
                downloader.normalise_soundcloud_url(url)

    def test_playlist_internal_track_uri_only_when_generated(self):
        self.assertEqual(downloader.normalise_playlist_track_url('https://api-v2.soundcloud.com/tracks/1234'),
                         'https://api-v2.soundcloud.com/tracks/1234')
        for bad in ['https://api-v2.soundcloud.com/tracks/not-numeric', 'https://api-v2.soundcloud.com/users/2',
                    'https://evil.com/tracks/1234']:
            with self.assertRaises(downloader.DownloadError):
                downloader.normalise_playlist_track_url(bad)

    def test_preview_and_drm_rejected(self):
        with self.assertRaises(downloader.DownloadError):
            downloader.choose_format({'formats': [
                {'format_id': 'hls_aac_160k_preview', 'acodec': 'aac'},
                {'format_id': 'hls-aes_aac_160k', 'acodec': 'aac'},
                {'format_id': 'hls_drm', 'acodec': 'aac', 'has_drm': True},
            ]})
        quality = downloader.choose_format({'formats': [
            {'format_id': 'http_mp3_128k', 'acodec': 'mp3', 'abr': 128},
            {'format_id': 'hls_aac_160k_preview', 'acodec': 'aac'},
        ]})
        self.assertEqual(quality['format_id'], 'http_mp3_128k')
        self.assertEqual(downloader.quality_label(quality), 'Source: mp3, reported 128 kbps')

    def test_safe_filename(self):
        self.assertEqual(downloader.safe_name('../dirty\\:filename?*'), 'dirty filename')
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            (folder/'Song.mp3').write_bytes(b'first')
            self.assertEqual(downloader.unique_name(folder, 'Song.mp3').name, 'Song (2).mp3')

    def test_track_pipeline_with_faked_upstream_and_real_mp3(self):
        # Test real local file packaging and ffprobe validation without claiming live SoundCloud access.
        with tempfile.TemporaryDirectory() as td:
            wav = Path(td)/'synthetic.mp3'
            subprocess.run(['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error',
                            '-f', 'lavfi', '-i', 'sine=frequency=400:duration=1',
                            '-q:a', '6', str(wav)], check=True)
            def fake_info(url, flat=False):
                if '/sets/' in url:
                    return {'_type': 'playlist', 'title': 'Test Mix', 'entries': [
                        {'url': 'https://soundcloud.com/demo/song-one'},
                        {'url': 'https://api-v2.soundcloud.com/tracks/123'},
                    ]}
                return {'title': 'Song' if 'song-one' in url else 'Song two', 'uploader': 'Demo Artist',
                        'duration': 1, 'formats': [{'format_id': 'mp3', 'acodec': 'mp3', 'abr': 128}]}
            def fake_command(args, timeout=0, update=None):
                if '-x' in args:
                    output = args[args.index('--output') + 1].replace('%(ext)s', 'mp3')
                    Path(output).write_bytes(wav.read_bytes())
                    if update:
                        update('[download] 100%')
                return ''
            with patch.object(downloader, 'get_info', fake_info), patch.object(downloader, 'command', fake_command):
                single = downloader.run_download('https://soundcloud.com/demo/song-one', Path(td)/'single')
                self.assertEqual(single[1], 'Demo Artist - Song.mp3')
                self.assertTrue(single[0].is_file())
                self.assertEqual(single[4], 'Source: mp3, reported 128 kbps')
                playlist = downloader.run_download('https://soundcloud.com/demo/sets/test', Path(td)/'playlist')
                self.assertEqual(playlist[1], 'Test Mix.zip')
                with zipfile.ZipFile(playlist[0]) as z:
                    self.assertEqual(sorted(z.namelist()), ['Test Mix/Demo Artist - Song two.mp3',
                                                            'Test Mix/Demo Artist - Song.mp3'])


if __name__ == '__main__':
    unittest.main()
