import json
import os
import threading
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

from gateway import wan_gateway as gateway


class RenderProfileTests(unittest.TestCase):
    def test_default_and_opt_in_profiles_keep_shape_and_seed(self):
        common = dict(prompt='A teapot', negative='', image=None, seed=17,
                      resolution=500, duration=3, fps=12)
        for device, step_counts in [('cpu', (6, 8, 10)), ('cuda', (8, 12, 16))]:
            with self.subTest(device=device), patch.dict(os.environ, {'STUDIO_T4_LIMITED': 'true'}):
                default = gateway.workflow(**common, device=device)
                for profile, steps in zip(('fast', 'balanced', 'detail'), step_counts):
                    graph = gateway.workflow(**common, device=device, render_profile=profile)
                    self.assertEqual(graph['55'], default['55'])
                    self.assertEqual(graph['57'], default['57'])
                    self.assertEqual(graph['58'], default['58'])
                    self.assertEqual(graph['3']['inputs'], {**default['3']['inputs'], 'steps': steps})
                self.assertEqual(default['3']['inputs']['steps'], step_counts[-1])
                self.assertEqual(default['55']['inputs']['length'], 37)
                self.assertEqual(gateway.capabilities(device)['render_profiles'][-1],
                                 {'value': 'detail', 'steps': step_counts[-1], 'default': True})

    def test_device_limits_still_apply_to_every_profile(self):
        with patch.dict(os.environ, {'STUDIO_T4_LIMITED': 'true'}):
            for device in ('cpu', 'cuda'):
                for profile in gateway.RENDER_PROFILE_STEPS:
                    for settings in ((1000, 3, 4), (500, 15, 4), (500, 3, 24)):
                        with self.subTest(device=device, profile=profile, settings=settings):
                            with self.assertRaises(ValueError):
                                gateway.settings_for(device, *settings, 'square', profile)

    def test_legacy_render_is_preserved(self):
        graph = gateway.workflow('A teapot', '', 'input.png', preset='balanced')
        self.assertEqual(graph['3']['inputs']['steps'], 10)
        self.assertEqual(graph['55']['inputs']['length'], 17)
        self.assertEqual(graph['57']['inputs']['fps'], 8)

    def test_authenticated_video_submission_reports_effective_profile(self):
        run_id = '49d72a22-909e-4d5d-a003-b9fec6fd75bf'
        health = {'status': 'ready', 'device': 'cpu', 'queue': 0, 'modes': ['Text to video', 'Text to image']}
        token = 'unit-test-token-for-localhost-only'
        boundary = 'wan-test-boundary'
        fields = {'mode': 'Text to video', 'prompt': 'A teapot', 'aspect': 'square',
                  'resolution': '500', 'duration': '3', 'fps': '4', 'seed': '17', 'render_profile': 'fast'}

        with patch.object(gateway, 'DB', ':memory:'), \
                patch.object(gateway, 'TOKEN', token), patch.object(gateway, 'health', return_value=health), \
                patch.object(gateway, 'cj', return_value={'prompt_id': run_id}) as engine:
            with gateway.ThreadingHTTPServer(('127.0.0.1', 0), gateway.Handler) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    def submit(values, authorized=True):
                        multipart = ''.join(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'
                                            for key, value in values.items()) + f'--{boundary}--\r\n'
                        headers = {'Content-Type': f'multipart/form-data; boundary={boundary}', 'X-Video-User': 'unit-test'}
                        if authorized:
                            headers['Authorization'] = f'Bearer {token}'
                        request = urllib.request.Request(f'http://127.0.0.1:{server.server_port}/jobs',
                                                         multipart.encode(), headers)
                        with urllib.request.urlopen(request, timeout=5) as response:
                            return response.status, json.load(response)

                    invalid = [(fields, False, 401), ({**fields, 'render_profile': 'ultra'}, True, 400),
                               ({**fields, 'mode': 'Text to image'}, True, 400),
                               ({**fields, 'resolution': ''}, True, 400)]
                    for values, authorized, code in invalid:
                        with self.assertRaises(urllib.error.HTTPError) as response:
                            submit(values, authorized)
                        try:
                            self.assertEqual(response.exception.code, code)
                        finally:
                            response.exception.close()
                    engine.assert_not_called()

                    status, job = submit(fields)
                    self.assertEqual(status, 202)
                    self.assertEqual(job['id'], run_id)
                    self.assertEqual(job['render'], {'profile': 'fast', 'device': 'cpu', 'seed': 17,
                                                   'width': 512, 'height': 512, 'frames': 13, 'fps': 4, 'steps': 6})
                    graph = engine.call_args.args[1]['prompt']
                    self.assertEqual(graph['3']['inputs']['steps'], 6)
                    self.assertNotIn('start_image', graph['55']['inputs'])
                finally:
                    server.shutdown()
                    thread.join(timeout=5)


if __name__ == '__main__':
    unittest.main()
