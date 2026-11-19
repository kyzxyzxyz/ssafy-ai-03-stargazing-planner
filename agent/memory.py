"""대화 맥락 (F3010)

보관: 직전 조건, 직전 추천 요약(번호로 고를 수 있게), 직전 요청·응답 한 줄.
보관하지 않음: Tool 원본 응답.
"""
import threading

MEMORY_FIELDS = ("conditions", "recommendations", "last_message", "last_answer")


class MemoryStore:
    def __init__(self):
        self._data: dict[str, dict] = {}
        self._lock = threading.Lock()

    def get(self, session_id: str) -> dict:
        with self._lock:
            return dict(self._data.get(session_id, {}))

    def update(self, session_id: str, **values):
        with self._lock:
            cur = self._data.setdefault(session_id, {})
            cur.update({k: v for k, v in values.items() if k in MEMORY_FIELDS})

    def clear(self, session_id: str):
        with self._lock:
            self._data.pop(session_id, None)


memory = MemoryStore()


def merge_conditions(previous: dict | None, new: dict, is_followup: bool) -> dict:
    """후속 요청이면 이번에 말한 조건만 덮어쓰고 나머지는 유지한다"""
    if not is_followup or not previous:
        return dict(new)
    merged = dict(previous)
    merged.update({k: v for k, v in new.items() if v is not None})
    return merged
