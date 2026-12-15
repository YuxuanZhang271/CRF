"""Internal Voice Only backend. No camera, control node or driver imports."""
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
import json
from urllib.parse import parse_qs, urlsplit

from llm import microphones
from llm.voice_mqtt import VoiceCoordinator, VoiceService, voice_config
from utilities.config import load_flex_endo_settings
from utilities.recording.server import RecordingArchive, STATIC, ViewerHandler
from utilities.runtime.status import Recorder


class Handler(ViewerHandler):
    timeout = 3

    def log_message(self, *args):
        pass

    def do_GET(self):
        url = urlsplit(self.path)
        srv = self.server
        if url.path == '/':
            self._send(200, 'text/html; charset=utf-8', (STATIC / 'voice_only.html').read_bytes())
        elif url.path in ('/static/llm.js', '/static/voice_only.js', '/static/keyboard.js'):
            self._send(200, 'text/javascript', (STATIC / url.path.split('/')[-1]).read_bytes())
        elif url.path == '/api/llm':
            try:
                cursor = int(parse_qs(url.query).get('after', ['0'])[0])
            except ValueError:
                return self._json({'error': 'Invalid cursor'}, 400)
            self._json(srv.llm.snapshot(cursor))
        elif url.path == '/api/llm/microphones':
            try:
                self._json({'devices': microphones.inputs()})
            except Exception as exc:
                self._json({'error': str(exc)}, 503)
        elif url.path == '/api/voice':
            self._json({'mqtt': srv.coordinator.snapshot(), 'recording': srv.recorder.status()})
        else:
            super().do_GET()

    def do_POST(self):
        srv = self.server
        origin = self.headers.get('Origin')
        if origin and origin != f"http://{self.headers.get('Host')}":
            return self._json({'error': 'Invalid origin'}, 403)
        try:
            size = int(self.headers.get('Content-Length', 0))
            if not 0 < size <= 4096 or self.headers.get_content_type() != 'application/json':
                raise ValueError('Expected JSON')
            body = json.loads(self.rfile.read(size))
            if not isinstance(body, dict) or srv.stopping:
                raise ValueError('Invalid request or session closing')
            if self.path == '/api/llm/listen':
                result = srv.llm.set_enabled(body.get('enabled'))
            elif self.path == '/api/cmd/interrupt':
                result = srv.coordinator.send({'action': 'stop', 'target': None}, None)
            elif self.path == '/api/voice/confirm-idle':
                with srv.node.control_lock:
                    if srv.llm.recording_snapshot()['enabled'] or body.get('verified') is not True:
                        raise ValueError('Turn LISTEN off and verify the remote controller is idle.')
                    srv.coordinator.confirm_idle(body.get('requestId'))
                    result = {'ok': True}
            elif self.path == '/api/llm/microphones':
                result = srv.llm.set_microphones(body.get('primary'), body.get('reference'), body.get('dual'))
            elif self.path == '/api/recording/start':
                result = srv.recorder.start()
            elif self.path == '/api/recording/stop' and body.get('confirmed') is True:
                result = srv.recorder.stop()
            else:
                return self._json({'error': 'Unsupported request'}, 404)
            self._json(result)
        except (ValueError, RuntimeError, OSError) as exc:
            self._json({'error': str(exc)}, 409)


class VoiceServer(ThreadingHTTPServer):
    stopping = interrupting = False

    def __init__(self, settings):
        super().__init__((settings.web_host, settings.web_port), Handler)
        self.archive = RecordingArchive(settings.recordings_dir)
        self.recorder = Recorder(self, settings.recordings_dir, segment_seconds=settings.segment_seconds,
                                 state_hz=settings.state_hz)
        # LLMService uses the shared control lock and revision for utterance ownership.
        self.coordinator = self.node = self.tasks = VoiceCoordinator(settings, self.recorder)

        def recognizer():
            from streamingcommand import StreamingCommand
            return StreamingCommand(config=voice_config(settings.llm_config_path))

        self.llm = VoiceService(self, settings.llm_config_path, settings.microphone, factory=recognizer,
                                dual_mic=settings.dual_mic, reference_microphone=settings.reference_microphone)

    def snapshot(self):
        return {'config': {'mode': 'VoiceOnly'}, 'robot': {}, 'camera': {},
                'llm': self.llm.recording_snapshot()}


def main():
    settings = load_flex_endo_settings()
    if not settings.llm_enabled:
        raise ValueError('Voice Only requires components.llm')
    with VoiceServer(settings) as srv, ExitStack() as stack:
        stack.callback(srv.recorder.close)
        srv.coordinator.thread.start()
        stack.callback(srv.coordinator.close)
        stack.callback(srv.llm.close)
        srv.llm.start()
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            with srv.node.control_lock:
                srv.stopping = True
                srv.coordinator.closed.set()


if __name__ == '__main__':
    main()
