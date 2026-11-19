"""로깅 서브 Agent (F3013)

이벤트 버스를 구독해 받는 즉시 세션 단위 실행 로그로 저장한다.
수집과 저장에는 LLM 을 쓰지 않는다. 발생한 사실을 그대로 남긴다.
저장소는 save 함수로 주입받는다 (Agent 가 서버 코드에 의존하지 않도록).
"""
from typing import Callable

from .events import EventBus


class LoggingAgent:
    def __init__(self, save: Callable[[dict], None]):
        self._save = save
        self._unsubscribe = None
        self.failures = 0           # 저장 실패 횟수 (실패해도 대화는 계속된다)

    def start(self, bus: EventBus):
        if self._unsubscribe is None:
            self._unsubscribe = bus.subscribe(self.on_event)

    def stop(self):
        if self._unsubscribe:
            self._unsubscribe()
            self._unsubscribe = None

    @property
    def running(self) -> bool:
        return self._unsubscribe is not None

    def on_event(self, event: dict):
        try:
            self._save(event)
        except Exception:
            self.failures += 1
