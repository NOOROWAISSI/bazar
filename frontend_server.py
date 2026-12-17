"""Run public and internal callback listeners in one frontend process."""
from threading import Thread

from waitress import create_server

from frontend import app, callback_app


def main():
    # Bind both listeners before accepting requests. Separate Waitress dispatchers
    # have independent worker pools but use the same imported cache instance.
    callbacks = create_server(callback_app, host='0.0.0.0', port=5005, threads=2)
    public = create_server(app, host='0.0.0.0', port=5000, threads=4)
    Thread(target=callbacks.run, daemon=True, name='callbacks').start()
    public.run()


if __name__ == '__main__':
    main()
