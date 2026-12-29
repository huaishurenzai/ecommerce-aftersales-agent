"""Disposable RabbitMQ node for local integration tests on Windows."""
import json
import os
from pathlib import Path
import secrets
import time

import pika


def start_broker(stack, tmp, launch, port, env):
    local = Path(__file__).resolve().parents[1] / ".local"
    otp = Path(os.getenv("ERLANG_HOME", local / "otp"))
    home = Path(os.environ["RABBITMQ_HOME"]) if os.getenv("RABBITMQ_HOME") else next(
        (local / "rmq").glob("rabbitmq_server-*"))
    epmd = next(otp.glob("erts-*/bin/epmd.exe"))
    amqp_port = port()
    queue = "refund-" + secrets.token_hex(6)
    password = secrets.token_hex(18)
    config = tmp / "rabbitmq.conf"
    config.write_text(f"listeners.tcp.1 = 127.0.0.1:{amqp_port}\n"
                      f"default_user = refund\ndefault_pass = {password}\n"
                      "distribution.listener.interface = 127.0.0.1\n", encoding="ascii")
    node = dict(os.environ, ERL_LIBS=str(home / "plugins"), ERL_EPMD_PORT=str(port()),
                ERL_EPMD_ADDRESS="127.0.0.1", RABBITMQ_BASE=str(tmp / "rabbit"),
                RABBITMQ_CONFIG_FILE=str(config), RABBITMQ_DIST_PORT=str(port()),
                RABBITMQ_NODENAME="refund" + secrets.token_hex(6) + "@localhost",
                HOMEDRIVE=tmp.drive, HOMEPATH=str(tmp)[len(tmp.drive):], USERPROFILE=str(tmp))
    launch("epmd", [epmd, "-address", "127.0.0.1", "-port", node["ERL_EPMD_PORT"]], env=node)
    proc = launch("rabbit", [otp / "bin/erl.exe", "+S", "2:2", "-noinput", "-boot", "start_sasl",
                             "-s", "rabbit", "boot"], env=node)
    env.update(SPRING_RABBITMQ_HOST="127.0.0.1", SPRING_RABBITMQ_PORT=str(amqp_port),
               SPRING_RABBITMQ_USERNAME="refund", SPRING_RABBITMQ_PASSWORD=password,
               REFUND_ASYNC_QUEUE=queue)
    params = pika.ConnectionParameters("127.0.0.1", amqp_port, heartbeat=0,
        credentials=pika.PlainCredentials("refund", password), socket_timeout=3)
    for _ in range(240):
        if proc.poll() is not None:
            raise RuntimeError("RabbitMQ exited during startup")
        try:
            connection = pika.BlockingConnection(params)
            break
        except pika.exceptions.AMQPConnectionError:
            time.sleep(.25)
    else:
        raise TimeoutError("RabbitMQ did not start")
    stack.callback(connection.close)
    channel = connection.channel()
    channel.confirm_delivery()
    return Broker(channel, queue)


class Broker:
    def __init__(self, channel, queue):
        self.channel, self.queue = channel, queue

    def status(self, suffix=""):
        return self.channel.queue_declare(queue=self.queue + suffix, passive=True).method

    def publish(self, ticket, attempt):
        self.channel.basic_publish("", self.queue,
            json.dumps({"id":ticket, "failures":attempt}).encode(),
            pika.BasicProperties(delivery_mode=2), mandatory=True)
