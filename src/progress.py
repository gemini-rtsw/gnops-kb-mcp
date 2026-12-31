"""Where a load is: printed for the installer and the log, and the last line is in /health while the server loads."""
import time

now = ""


def say(text: str) -> None:
    global now
    now = text
    print(text, flush=True)


def meter(what: str, total: int, every: float = 10):
    """Call it with the bytes that came; it says how far a big download is, every few seconds."""
    done, last = 0, time.monotonic()

    def more(n: int) -> None:
        nonlocal done, last
        done += n
        if time.monotonic() - last >= every:
            last = time.monotonic()
            say(f"  {what}: {done >> 20} of {total >> 20} MB")
    return more
