"""Run backup purchase ingress and internal replication in one process."""
from threading import Thread

from waitress import create_server

from order import app, replication_app


def main():
    replication = create_server(replication_app, host="0.0.0.0", port=5006, threads=2)
    public = create_server(app, host="0.0.0.0", port=5004, threads=4)
    Thread(target=replication.run, daemon=True, name="replication").start()
    public.run()


if __name__ == "__main__":
    main()
