"""LLM 연결 (SSAFY GMS, OpenAI 호환). 모델은 분석 · 계획 · 말하기에만 쓴다"""
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI

from . import config


class LLM:
    def __init__(self):
        key = config.gms_key()
        self.available = bool(key)
        self.calls = 0
        self._chat = (ChatOpenAI(model=config.MODEL, api_key=key, base_url=config.GMS_BASE_URL,
                                 timeout=config.LLM_TIMEOUT, temperature=0, max_retries=1)
                      if key else None)

    def structured(self, schema, system: str, user: str):
        self.calls += 1
        return self._chat.with_structured_output(schema).invoke(
            [SystemMessage(system), HumanMessage(user)])

    def text(self, system: str, user: str) -> str:
        self.calls += 1
        return self._chat.invoke([SystemMessage(system), HumanMessage(user)]).content
