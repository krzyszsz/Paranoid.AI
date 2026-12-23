"""One cancellable transfer shared by all clients of a controller job."""

import re
import shutil
import threading


class Transfer:
    def __init__(self, file, queued=False):
        self._running = threading.Event()
        self._running.set()
        self._progress = dict(
            file=file,
            model=file,
            queued=queued,
            phase="Connecting",
            part=1,
            parts=1,
            received=0,
            total=0,
        )

    @property
    def paused(self):
        return not self._running.is_set()

    def pause(self, paused):
        if paused:
            self._running.clear()
        else:
            self._running.set()

    def ready(self, cancel):
        while not cancel.is_set():
            if self._running.wait(0.1):
                return not cancel.is_set()
        return False

    def update(self, **values):
        # Publish an immutable snapshot; /info never waits for a network read.
        self._progress = {**self._progress, **values}

    def snapshot(self):
        return dict(self._progress, paused=self.paused)


class InvalidRange(Exception):
    pass


def _stream(url, headers, check_response, path, size, transfer, cancel):
    import requests

    offset = path.stat().st_size if path.exists() else 0
    if size and offset == size:
        return True
    if size and offset > size:
        raise InvalidRange
    transfer.update(phase="Connecting", received=offset)
    with requests.get(
        url,
        headers={**headers, "Range": f"bytes={offset}-"},
        timeout=(15, 30),
        stream=True,
    ) as response:
        if cancel.is_set() or transfer.paused:
            return False
        if response.status_code == 416:
            raise InvalidRange
        check_response(response)
        if response.status_code == 206:
            span = re.fullmatch(
                r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", "")
            )
            if not span:
                raise InvalidRange
            start, end, total = map(int, span.groups())
            if (
                start != offset
                or start > end
                or end != total - 1
                or (size and size != total)
            ):
                raise InvalidRange
        elif response.status_code == 200:
            # Some mirrors ignore Range. Never append a full response.
            offset = 0
            total = size or int(response.headers.get("Content-Length", 0))
        else:
            raise ValueError("Unexpected download response. Retry to resume.")
        if total and total - offset > shutil.disk_usage(path.parent).free:
            raise ValueError(
                "Not enough disk space. Free space in the data directory and retry."
            )
        transfer.update(phase="Downloading", total=total, received=offset)
        with path.open("ab" if offset else "wb") as out:
            for chunk in response.iter_content(1024**2):
                if cancel.is_set() or transfer.paused:
                    return False
                if total and out.tell() + len(chunk) > total:
                    raise InvalidRange
                out.write(chunk)
                transfer.update(received=out.tell())
            if total and out.tell() < total:
                raise ValueError("Incomplete download. Retry to resume.")
    return True


def receive(url, headers, check_response, path, size, transfer, cancel, log):
    """Reconnect from bytes actually written, never from a client's counter."""
    import requests

    failures = 0
    while transfer.ready(cancel):
        try:
            if _stream(url, headers, check_response, path, size, transfer, cancel):
                return
        except requests.RequestException:
            if failures >= 2:
                raise ValueError(
                    "Connection lost. Retry to resume from the saved bytes."
                ) from None
            failures += 1
            log(f"Connection interrupted. Reconnecting ({failures}/2).")
            transfer.update(phase="Reconnecting")
            cancel.wait(failures)
