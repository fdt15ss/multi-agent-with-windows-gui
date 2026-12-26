"""의뢰를 외부 모델에 보내도 되는지 정하는 규칙."""
from collections.abc import Callable

from .prompts import FormatError
from .store import Options


def initial_visibility(options: Options, classify: Callable[[], str]) -> str:
    """public, private, unsure 중 하나. unsure는 사용자에게 물어야 한다."""
    if options.private or options.files or options.dir:
        return "private"
    try:
        return classify()
    except FormatError:
        return "unsure"
