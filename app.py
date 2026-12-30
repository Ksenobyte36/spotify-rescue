"""Launcher: py app.py [port] [--host HOST]. Дефолт 127.0.0.1:8765."""
import sys

import uvicorn


def main():
    args = sys.argv[1:]
    host = '127.0.0.1'
    port = 8765
    if '--host' in args:
        i = args.index('--host')
        host = args[i + 1]
        del args[i:i + 2]
    if args:
        port = int(args[0])
    print(f'Spotify Rescue: http://{host}:{port}')
    uvicorn.run('spotify_rescue.server:app', host=host, port=port, log_level='warning')


if __name__ == '__main__':
    main()