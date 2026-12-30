"""EN: Fake Telegram Bot API for tests: accepts every message and writes its text to a log file.
RU: Поддельный Telegram Bot API для тестов: принимает любое сообщение и пишет его текст в файл журнала.
"""
import http.server
import sys
import urllib.parse

PORT, LOG = int(sys.argv[1]), sys.argv[2]


class Handler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
        text = urllib.parse.parse_qs(body).get("text", [""])[0]
        with open(LOG, "a", encoding="utf-8") as log:
            log.write(f"===\n{text}\n")
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"ok":true}')

    def log_message(self, *args):
        pass


http.server.HTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
