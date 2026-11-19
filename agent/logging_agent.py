"""로깅 서브 Agent (F3013, 심화 F3020)

이벤트 버스를 구독해 받는 즉시 세션 단위 실행 로그로 저장한다.
수집과 저장에는 LLM 을 쓰지 않는다. 발생한 사실을 그대로 남긴다.

실행이 끝나면(run_end) 그 실행의 이벤트로 이상 징후를 규칙으로 판정해 저장한다.
경고가 나온 실행에만, 진단기(LLM)가 주어졌으면 별도 스레드에서 원인을 진단해 판정과 따로 저장한다.
진단이 실패해도 판정과 실행 로그는 그대로 남는다.

저장소 · 진단기는 함수로 주입받는다 (Agent 가 서버 코드에 의존하지 않도록).
"""
import threading
from typing import Callable

from .events import EventBus
from .monitor import DIAGNOSE_SYSTEM, check_run, summarize_for_diagnosis


class LoggingAgent:
    def __init__(self, save: Callable[[dict], None], save_check: Callable[[dict], None] | None = None,
                 save_diagnosis: Callable[[str, str, str], None] | None = None,
                 diagnose: Callable[[str, str], str] | None = None, background: bool = True):
        self._save = save
        self._save_check = save_check
        self._save_diagnosis = save_diagnosis
        self._diagnose = diagnose                # (system, user) → text. 이상 판정에만 쓴다
        self._background = background
        self._runs: dict[str, list[dict]] = {}   # run_id → 이벤트 (판정용, run_end 에서 비운다)
        self._unsubscribe = None
        self.failures = 0                       # 저장 실패 횟수 (실패해도 대화는 계속된다)
        self.diagnoses = 0                      # LLM 진단 호출 수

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
        if self._save_check is None:
            return
        self._runs.setdefault(event["run_id"], []).append(event)
        if event["type"] == "run_end":
            self._finish(event["session_id"], event["run_id"], self._runs.pop(event["run_id"], []))

    def _finish(self, session_id: str, run_id: str, events: list[dict]):
        check = check_run(events)
        try:
            self._save_check({"session_id": session_id, "run_id": run_id, **check})
        except Exception:
            self.failures += 1
            return
        if check["verdict"] == "anomaly" and self._diagnose and self._save_diagnosis:
            job = lambda: self._run_diagnosis(run_id, events, check)
            threading.Thread(target=job, daemon=True).start() if self._background else job()

    def _run_diagnosis(self, run_id: str, events: list[dict], check: dict):
        self.diagnoses += 1
        try:
            text = self._diagnose(DIAGNOSE_SYSTEM, summarize_for_diagnosis(events, check))
            self._save_diagnosis(run_id, "done", text)
        except Exception:
            try:
                self._save_diagnosis(run_id, "failed", None)
            except Exception:
                self.failures += 1
