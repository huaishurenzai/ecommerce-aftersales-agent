"""Hold AMQP Basic.Ack on a private loopback connection until the test worker exits."""
import select
import socket
import socketserver
import threading


def start_ack_hold(stack, broker_port):
    held = threading.Event()
    release = threading.Event()

    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            try:
                self.forward()
            except ConnectionError:
                # The worker terminates with open AMQP connections.
                return

        def forward(self):
            with socket.create_connection(("127.0.0.1", broker_port)) as broker:
                broker.settimeout(5)
                data = b""
                header = True
                while not release.is_set():
                    for source in select.select([self.request, broker], [], [], .25)[0]:
                        part = source.recv(65536)
                        if not part:
                            return
                        if source is broker:
                            self.request.sendall(part)
                            continue
                        data += part
                        if header:
                            if len(data) < 8:
                                continue
                            broker.sendall(data[:8])
                            data = data[8:]
                            header = False
                        while len(data) >= 7:
                            size = 8 + int.from_bytes(data[3:7], "big")
                            if len(data) < size:
                                break
                            # AMQP 0-9-1 method frame, class 60, method 80.
                            if data[0] == 1 and data[7:11] == bytes([0, 60, 0, 80]):
                                held.set()
                                release.wait(60)
                                return
                            broker.sendall(data[:size])
                            data = data[size:]

    proxy = stack.enter_context(socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler))
    proxy.daemon_threads = True
    threading.Thread(target=proxy.serve_forever, daemon=True).start()
    stack.callback(proxy.shutdown)
    stack.callback(release.set)
    return proxy.server_address[1], held, release
