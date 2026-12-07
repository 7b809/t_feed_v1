"""In-process per-index WebSocket fanout for the single-worker API."""
import asyncio
from collections import defaultdict


class StreamHub:
    def __init__(self, queue_size: int = 8):
        self._queue_size = queue_size
        self._subscribers = defaultdict(set)
        self._latest = {}
        self._sequences = defaultdict(int)
        self._lock = asyncio.Lock()

    async def latest(self, index: str):
        async with self._lock:
            item = self._latest.get(index)
            return dict(item) if item else None

    async def subscribe(self, index: str):
        queue = asyncio.Queue(maxsize=self._queue_size)
        async with self._lock:
            self._subscribers[index].add(queue)
            if index in self._latest:
                queue.put_nowait(dict(self._latest[index]))
        return queue

    async def unsubscribe(self, index: str, queue):
        async with self._lock:
            self._subscribers[index].discard(queue)
            if not self._subscribers[index]:
                self._subscribers.pop(index, None)

    async def publish(self, index: str, message: dict):
        async with self._lock:
            self._sequences[index] += 1
            message = dict(message)
            message["sequence"] = self._sequences[index]
            self._latest[index] = message
            for queue in tuple(self._subscribers.get(index, ())):
                if queue.full():
                    try:
                        queue.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                try:
                    queue.put_nowait(dict(message))
                except asyncio.QueueFull:
                    pass
            return message


hub = StreamHub()
