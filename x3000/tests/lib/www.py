#!/usr/bin/env python3
"""x3000/tests/lib/www.py DIR FAILFILE — the tests' http server.

Serves DIR on an ephemeral 127.0.0.1 port, like feed_serve, and fails on
demand, as GitHub Pages now and then does: each FAILFILE line
"<path> <count> [<user-agent substring>]" makes the next <count> GETs of
/<path> (from a client whose User-Agent contains the substring, if
given) answer 503. One request at a time, so the counts need no lock.
"""
import functools
import http.server
import sys

DIRECTORY, FAILFILE = sys.argv[1], sys.argv[2]


class Handler(http.server.SimpleHTTPRequestHandler):
    def injected_failure(self):
        try:
            with open(FAILFILE) as f:
                rules = [line.split() for line in f if line.strip()]
        except FileNotFoundError:
            return False
        agent = self.headers.get("User-Agent", "")
        for rule in rules:
            path, count = rule[0], int(rule[1])
            if (count > 0 and self.path == "/" + path
                    and (len(rule) < 3 or rule[2] in agent)):
                rule[1] = str(count - 1)
                with open(FAILFILE, "w") as f:
                    f.writelines(" ".join(r) + "\n" for r in rules)
                return True
        return False

    def do_GET(self):
        if self.injected_failure():
            self.send_error(503, "injected failure")
            return
        super().do_GET()


server = http.server.HTTPServer(
    ("127.0.0.1", 0), functools.partial(Handler, directory=DIRECTORY))
print(f"Serving HTTP on 127.0.0.1 port {server.server_address[1]} ", flush=True)
server.serve_forever()
