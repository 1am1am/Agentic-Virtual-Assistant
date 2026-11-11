#!/usr/bin/env python3
"""Start CampusQuest and, when installed, local Ollama with one command."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import ai_provider
from server import create_server


def find_ollama():
    return shutil.which('ollama') or next((str(path) for path in (
        Path.home() / '.local/opt/ollama/bin/ollama',
        Path('/usr/local/bin/ollama'), Path('/usr/bin/ollama'))
        if path.is_file() and os.access(path, os.X_OK)), None)


def main():
    from runtime_config import load_local_settings
    load_local_settings()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--model', default=os.environ.get('NHIP_MODEL', 'qwen3:4b-instruct'))
    parser.add_argument('--no-start-ollama', action='store_true', help='Use an existing Ollama only; never launch a new process')
    args = parser.parse_args()
    os.environ['NHIP_MODEL'] = args.model
    try:
        provider = ai_provider.active_provider()
        endpoint = ai_provider._configuration()[0] if provider == 'ollama' else None
        server = create_server(port=args.port)
    except (ValueError, OSError, OverflowError) as exc:
        parser.exit(1, f'Không thể khởi động: {exc}\nCổng {args.port} có thể đang được sử dụng.\n')
    process = None
    log = None
    try:
        if provider == 'gemini':
            status = ai_provider.proposal_status()
            print(f'CampusQuest đang chạy: http://127.0.0.1:{args.port}', flush=True)
            print('AI Gemini · ' + status['model'] + (' · đã kết nối' if status['available'] else ' · chưa kết nối'), flush=True)
            print('Ctrl+C để dừng. Không khởi động Ollama trong chế độ Gemini.', flush=True)
            server.serve_forever()
            return
        try:
            ai_provider._request('/api/tags', 1)
        except (OSError, ValueError):
            binary = find_ollama()
            if binary and not args.no_start_ollama:
                artifacts = ROOT / 'artifacts'
                artifacts.mkdir(exist_ok=True)
                log = (artifacts / 'ollama.log').open('a')
                env = {**os.environ, 'OLLAMA_HOST': endpoint, 'OLLAMA_NO_CLOUD': '1'}
                process = subprocess.Popen([binary, 'serve'], env=env, stdout=log, stderr=subprocess.STDOUT)
                for _ in range(40):
                    if process.poll() is not None:
                        break
                    try:
                        ai_provider._request('/api/tags', .4)
                        break
                    except (OSError, ValueError):
                        time.sleep(.25)
        status = ai_provider.status()
        print(f'CampusQuest đang chạy: http://127.0.0.1:{args.port}', flush=True)
        if status['available']:
            print(f'AI cục bộ: {args.model} · Ollama {endpoint}', flush=True)
        else:
            print('AI chưa sẵn sàng. Chức năng đọc thông báo sẽ báo lỗi cho đến khi model sẵn sàng.', flush=True)
            if find_ollama():
                print(f'Tải model nếu chưa có: {find_ollama()} pull {args.model}', flush=True)
        print('Ctrl+C để dừng. Lịch bận được giữ trong trình duyệt.', flush=True)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        if log is not None:
            log.close()


if __name__ == '__main__':
    main()
