"""실제 에이전트와 화면을 대신하는 시험용 객체."""
from magent.agents import AgentResult

CLARIFY = "꼭 물어야 할 것이 있는지"  # 질문 판단 프롬프트에만 있는 문장


class FakeAgent:
    def __init__(self, name, replies=()):
        self.name = name
        self.replies = list(replies)
        self.prompts = []
        self.clarify = []  # 질문 판단에 줄 답. 비어 있으면 질문이 없다고 답한다
        self.clarify_prompts = []
        self.tools = []  # 답하기 전에 쓴 것으로 알릴 도구

    def run(self, prompt, web, timeout, on_tool=None):
        if CLARIFY in prompt:
            self.clarify_prompts.append(prompt)
            reply = self.clarify.pop(0) if self.clarify else '{"questions":[]}'
            return reply if isinstance(reply, AgentResult) else AgentResult(True, reply, "", 0.1)
        self.prompts.append(prompt)
        if not self.replies:
            raise AssertionError(f"{self.name}: 예상하지 못한 호출\n{prompt[:300]}")
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        for tool in self.tools if on_tool else ():
            on_tool(*tool)
        return reply if isinstance(reply, AgentResult) else AgentResult(True, reply, "", 0.1)


class FakeUI:
    def __init__(self, answers=()):
        self.answers = list(answers)
        self.messages = []
        self.questions = []
        self.asked = []
        self.replies = []  # ask에 줄 답 목록들

    def say(self, message):
        self.messages.append(message)

    def confirm(self, question, lines=()):
        self.messages.extend(lines)
        self.questions.append(question)
        if not self.answers:
            raise AssertionError(f"예상하지 못한 질문: {question}")
        return self.answers.pop(0)

    def ask(self, questions):
        self.asked.append(list(questions))
        if not self.replies:
            raise AssertionError(f"예상하지 못한 질문: {questions}")
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply
