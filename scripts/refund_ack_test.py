"""Hold XACK on a private loopback connection until the test worker exits."""
import select
import socket
import socketserver
import threading


def start_ack_hold(stack, redis_port):
    held = threading.Event()
    release = threading.Event()

    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            try:
                self.forward()
            except ConnectionError:
                # The worker terminates with open Redis connections.
                return

        def forward(self):
            with socket.create_connection(("127.0.0.1", redis_port)) as redis:
                redis.settimeout(5)
                data = b""
                # Jedis sends one command per round trip in the refund worker.
                while not release.is_set():
                    for source in select.select([self.request, redis], [], [], .25)[0]:
                        part = source.recv(65536)
                        if not part:
                            return
                        if source is redis:
                            self.request.sendall(part)
                        else:
                            data += part
                            if data.count(b"\r\n") < 3:
                                continue
                            if data.split(b"\r\n", 3)[2].upper() == b"XACK":
                                held.set()
                                release.wait(60)
                                return
                            redis.sendall(data)
                            data = b""

    proxy = stack.enter_context(socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler))
    proxy.daemon_threads = True
    threading.Thread(target=proxy.serve_forever, daemon=True).start()
    stack.callback(proxy.shutdown)
    stack.callback(release.set)
    return proxy.server_address[1], held, release
