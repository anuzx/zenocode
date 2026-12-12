"""The TUI channel: deliver outbox replies to the terminal.

# It only reads the outbox; input is the TUI's own
prompt, which writes to the inbox.
"""

import threading
import time

from src.runtime import db


class TuiChannel:
    def __init__(self, ui, channel="cli"):
        self.ui = ui
        self.channel = channel
        # One approval at a time: the worker asks, the main thread answers.
        self._approval_lock = threading.Condition()
        self._approval_request = None
        self._approval_answer = False

    def poll(self):
        """Deliver every pending reply for this channel, marking each sent."""
        sent = 0
        for message in db.pending(self.channel):
            self.ui.agent(message["text"])
            db.mark_sent(message["id"])
            sent += 1
        return sent

    def approve(self, reason):
        """The agent loop's approval hook.

        The loop runs on the worker thread, but prompt_toolkit must read from
        the main thread. So the worker parks the request here and the main
        thread asks (see serve()).
        """
        if threading.current_thread() is threading.main_thread():
            return self.ui.approve(reason)

        with self._approval_lock:
            self._approval_request = reason
            self._approval_lock.notify_all()
            while self._approval_request is not None:
                self._approval_lock.wait()
            return self._approval_answer

    def serve(self):
        """Main thread: answer a pending approval from the worker, if any."""
        with self._approval_lock:
            if self._approval_request is None:
                return
            reason = self._approval_request
        try:
            answer = self.ui.approve(reason)
        except Exception:  # never leave the worker waiting forever
            answer = False
        with self._approval_lock:
            self._approval_answer = answer
            self._approval_request = None
            self._approval_lock.notify_all()

    def wait(self, event_id, interval=0.1):
        """Poll until the worker finishes this event, delivering replies."""
        while True:
            event = db.get(event_id)
            if event is None or event["status"] in ("done", "failed"):
                break
            self.serve()
            self.poll()
            time.sleep(interval)
        self.poll()

