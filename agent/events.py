"""이벤트 버스 (F3012)

메인 Agent 는 publish() 로 외칠 뿐, 누가 듣는지 모른다.
구독자가 없어도, 구독자가 예외를 던져도 발행 쪽은 그대로 진행한다.
"""
import threading
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Callable

KST = timezone(timedelta(hours=9))


class EventBus:
    def __init__(self):
        self._subscribers: list[Callable[[dict], None]] = []
        self._seq: dict[str, int] = defaultdict(int)
        self._lock = threading.Lock()

    def subscribe(self, handler: Callable[[dict], None]) -> Callable[[], None]:
        """구독. 돌려주는 함수를 부르면 구독이 끊긴다"""
        self._subscribers.append(handler)

        def unsubscribe():
            if handler in self._subscribers:
                self._subscribers.remove(handler)
        return unsubscribe

    def publish(self, session_id: str, run_id: str, type: str, **payload) -> dict:
        with self._lock:
            self._seq[run_id] += 1
            seq = self._seq[run_id]
        event = {"session_id": session_id, "run_id": run_id, "seq": seq,
                 "ts": datetime.now(KST).isoformat(timespec="milliseconds"),
                 "type": type, "payload": payload}
        for handler in list(self._subscribers):
            try:
                handler(event)
            except Exception:       # 구독자의 실패가 메인 Agent 를 멈추지 않는다
                pass
        return event


bus = EventBus()
