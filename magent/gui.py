"""Windows 창."""
import ctypes
import html
import os
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import QFile, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QColor, QDesktopServices, QIcon, QKeySequence, QShortcut, QTextCursor, QTextDocument
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QSplitter, QStackedWidget, QTableWidget,
    QTableWidgetItem, QTabWidget, QTextBrowser, QVBoxLayout, QWidget)

from .activity import AGENTS, PURPOSES, details, summarize, totals
from .agents import make_client
from .config import DATA_DIR, ConfigError, load_config
from .health import ensure_ready
from .inputs import InputError
from .report import render_body, write_result
from .session import RESULTS_DIR, delete_requests, make_request
from .store import Store
from .text import printable
from .worker import Worker

ICON = Path(__file__).with_name("magent.ico")
STATUS = {"running": ("○", "중단됨"), "applying": ("▲", "파일 작업 중 끊김"), "done": ("✓", "완료"),
          "failed": ("✕", "실패"), "cancelled": ("–", "취소")}
WORKING = ("●", "진행 중")
UNDONE = ("↺", "되돌림")
AGENT_COLOR = {"hermes": "#d97706", "openclaw": "#0d9488"}  # 밝은 화면과 어두운 화면에서 모두 읽히는 색
STEP_ICON = {"done": "✓", "failed": "✕", "pending": "○"}
WELCOME = """무엇을 도와드릴까요?

· 로컬 LLM 실행 도구 3개를 비교해줘
· (메모 파일을 넣고) 회의록으로 정리해줘
· (폴더를 넣고) 파일을 종류별로 정리해줘"""
STYLE = """
#title { font-size: 17px; font-weight: 600; }
#meta, #activity, #server, #hint { color: palette(placeholder-text); }
#welcome { font-size: 15px; color: palette(placeholder-text); }
#notice { color: #c2410c; }
#primary { font-weight: 600; padding: 6px 18px; }
QListWidget { border: none; background: transparent; }
QListWidget::item { padding: 8px 6px; border-radius: 6px; }
QListWidget::item:selected { background: palette(highlight); color: palette(highlighted-text); }
QTextBrowser { border: none; background: transparent; }
"""


def _short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _label(name: str = "", *, wrap: bool = True) -> QLabel:
    """사용자나 모델이 쓴 글이 서식으로 해석되지 않는 라벨."""
    label = QLabel(objectName=name)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(wrap)
    return label


def _button(text: str, action, name: str = "") -> QPushButton:
    button = QPushButton(text, objectName=name)
    button.clicked.connect(lambda: action())
    return button


class ResultView(QTextBrowser):
    """모델이 쓴 마크다운을 보여준다. 그림이나 다른 파일은 읽지 않는다."""

    def __init__(self):
        super().__init__()
        self._text = ""
        self.setOpenLinks(False)
        self.anchorClicked.connect(self._open)

    def loadResource(self, kind, url):  # noqa: N802 - Qt 이름
        return None

    def show_markdown(self, text: str) -> None:
        if text == self._text:
            return  # 진행 상황만 바뀌었을 때 읽던 위치를 지킨다
        self._text = text
        # 결과에 HTML이 섞여 있으면 해석하지 않고 글자 그대로 보여준다.
        self.document().setMarkdown(printable(text, keep="\n\t"), QTextDocument.MarkdownFeature(
            QTextDocument.MarkdownFeature.MarkdownDialectGitHub | QTextDocument.MarkdownFeature.MarkdownNoHTML))
        self.moveCursor(QTextCursor.MoveOperation.Start)
        self.verticalScrollBar().setValue(0)

    def _open(self, url: QUrl) -> None:
        if url.scheme() in ("http", "https"):
            QDesktopServices.openUrl(url)


class ApprovalDialog(QDialog):
    """전체 작업 목록을 보여준다. [실행]을 직접 눌러야만 승인된다."""

    def __init__(self, parent, question: str, lines: list[str]):
        super().__init__(parent)
        self.setWindowTitle("파일 작업 확인")
        self.resize(680, 480)
        heading = _label("title")
        heading.setText(question)
        listing = QPlainTextEdit("\n".join(lines))
        listing.setReadOnly(True)
        note = _label("hint")
        note.setText("삭제하거나 덮어쓰지 않습니다. 실행한 뒤에도 되돌릴 수 있습니다.")
        self.run_button = _button("실행", self.accept)
        self.run_button.setAutoDefault(False)
        cancel = _button("실행 안 함", self.reject)
        cancel.setDefault(True)
        buttons = QHBoxLayout()
        buttons.addWidget(note, 1)
        buttons.addWidget(self.run_button)
        buttons.addWidget(cancel)
        layout = QVBoxLayout(self)
        layout.addWidget(heading)
        layout.addWidget(listing, 1)
        layout.addLayout(buttons)
        cancel.setFocus()


class QuestionDialog(QDialog):
    """처리하기 전에 물을 것을 보여준다. 건너뛰거나 창을 닫으면 모두 빈 답이 된다."""

    def __init__(self, parent, questions: list[str]):
        super().__init__(parent)
        self.setWindowTitle("확인할 것이 있습니다")
        self.setMinimumWidth(520)
        layout = QVBoxLayout(self)
        self.labels, self.fields = [], []
        for question in questions:
            label, field = _label(), QLineEdit()
            label.setText(printable(question))
            field.setMaxLength(1000)
            layout.addWidget(label)
            layout.addWidget(field)
            layout.addSpacing(8)
            self.labels.append(label)
            self.fields.append(field)
        note = _label("hint")
        note.setText("비워 둔 질문은 알아서 정합니다.")
        send = _button("답하고 계속", self.accept)
        send.setDefault(True)
        skip = _button("모두 건너뛰기", self.reject)
        skip.setAutoDefault(False)
        buttons = QHBoxLayout()
        buttons.addWidget(note, 1)
        buttons.addWidget(skip)
        buttons.addWidget(send)
        layout.addLayout(buttons)

    def answers(self) -> list[str]:
        accepted = self.result() == QDialog.DialogCode.Accepted
        return [field.text().strip() if accepted else "" for field in self.fields]


class Window(QWidget):
    servers_checked = Signal(str)

    def __init__(self, *, data_dir: Path = DATA_DIR, results_dir: Path = RESULTS_DIR, hermes=None, openclaw=None,
                 ready=ensure_ready, check_servers: bool = True):
        super().__init__()
        self.data_dir, self.results_dir, self.ready = data_dir, results_dir, ready
        self.store = Store(data_dir / "magent.db")
        self.shown: str | None = None
        self.files: list[str] = []
        self.folder: str | None = None
        self._wants_private = False
        self._sent: tuple | None = None  # 보냈지만 아직 기록에 남지 않은 입력
        self._activity, self._since = "", 0.0

        self.worker = Worker(data_dir, results_dir, hermes, openclaw, ready)
        self.worker.started.connect(self._on_started)
        self.worker.said.connect(self._on_said)
        self.worker.asked.connect(lambda question, lines: self.worker.answer(self.ask_user(question, lines)))
        self.worker.questioned.connect(lambda questions: self.worker.answer(self.ask_questions(questions)))
        self.worker.finished.connect(self._on_finished)
        self.servers_checked.connect(self._on_servers)
        self.clock = QTimer(self, interval=1000)
        self.clock.timeout.connect(self._tick)

        self.setWindowTitle("magent")
        self.setWindowIcon(QIcon(str(ICON)))
        self.setAcceptDrops(True)
        self.setStyleSheet(STYLE)
        self.resize(1080, 760)
        self._build()
        self.refresh()
        self.new_request()
        if check_servers:
            self.check_servers()

    # 화면 구성 --------------------------------------------------------------

    def _build(self) -> None:
        self.history = QListWidget()
        self.history.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.history.currentItemChanged.connect(
            lambda item, _old: item and self.show_request(item.data(Qt.ItemDataRole.UserRole)))
        self.history.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        delete = QAction("지우기", self.history)
        delete.setShortcut(QKeySequence(QKeySequence.StandardKey.Delete))
        delete.setShortcutContext(Qt.ShortcutContext.WidgetShortcut)
        delete.triggered.connect(lambda: self.delete_selected())
        self.history.addAction(delete)
        self.history.setContextMenuPolicy(Qt.ContextMenuPolicy.ActionsContextMenu)
        self.server = _label("server")
        self.server_button = _button("다시 확인", self.check_servers)
        left = QWidget()
        side = QVBoxLayout(left)
        side.addWidget(_button("+ 새 의뢰", self.new_request))
        side.addWidget(self.history, 1)
        side.addWidget(self.server)
        side.addWidget(self.server_button)

        self.title, self.meta = _label("title"), _label("meta")
        self.steps, self.activity = _label(), _label("activity")
        self.stop_button = _button("중단", self.stop)
        self.resume_button = _button("이어서 하기", self.resume)
        self.undo_button = _button("파일 되돌리기", self.undo)
        self.open_button = _button("결과 파일 열기", self.open_result)
        self.delete_button = _button("지우기", self.delete_selected)
        self.result = ResultView()
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(self.result, "결과")
        self.tabs.addTab(self._build_calls(), "에이전트 활동")
        line = QFrame(frameShape=QFrame.Shape.HLine, frameShadow=QFrame.Shadow.Sunken)
        now = QHBoxLayout()
        now.addWidget(self.activity, 1)
        now.addWidget(self.stop_button)
        actions = QHBoxLayout()
        for button in (self.open_button, self.undo_button, self.resume_button):
            actions.addWidget(button)
        actions.addStretch(1)
        actions.addWidget(self.delete_button)
        detail = QWidget()
        page = QVBoxLayout(detail)
        for item in (self.title, self.meta, self.steps, now, line, self.tabs, actions):
            page.addLayout(item) if isinstance(item, QHBoxLayout) else page.addWidget(item)
        page.setStretchFactor(self.tabs, 1)
        welcome = _label("welcome")
        welcome.setText(WELCOME)
        welcome.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pages = QStackedWidget()
        self.pages.addWidget(welcome)
        self.pages.addWidget(detail)

        self.notice = _label("notice")
        self.chips = QHBoxLayout()
        self.input = QPlainTextEdit()
        self.input.setPlaceholderText("의뢰를 입력하세요. 파일이나 폴더를 끌어다 놓을 수 있습니다. (Ctrl+Enter로 보내기)")
        self.input.setAcceptDrops(False)  # 끌어다 놓은 파일은 창이 받는다
        self.input.setTabChangesFocus(True)
        self.input.setFixedHeight(96)
        QShortcut(QKeySequence("Ctrl+Return"), self.input, self.send)
        self.private = QCheckBox("비공개 (이 컴퓨터에서만 처리)")
        self.private.clicked.connect(lambda on: setattr(self, "_wants_private", on))
        self.send_button = _button("보내기", self.send, "primary")
        controls = QHBoxLayout()
        controls.addWidget(_button("파일 추가", self.pick_files))
        controls.addWidget(_button("폴더 선택", self.pick_folder))
        controls.addWidget(self.private)
        controls.addStretch(1)
        controls.addWidget(self.send_button)
        right = QWidget()
        main = QVBoxLayout(right)
        main.addWidget(self.pages, 1)
        main.addWidget(self.notice)
        main.addLayout(self.chips)
        main.addWidget(self.input)
        main.addLayout(controls)

        split = QSplitter()
        split.addWidget(left)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        split.setSizes([270, 810])
        split.setChildrenCollapsible(False)
        QVBoxLayout(self).addWidget(split)
        self._show_attachments()

    def _build_calls(self) -> QWidget:
        self.call_totals = _label("hint")
        self.calls = QTableWidget(0, 4)
        self.calls.setHorizontalHeaderLabels(["에이전트", "한 일", "시간", "답"])
        self.calls.verticalHeader().hide()
        self.calls.setShowGrid(False)
        self.calls.setWordWrap(False)
        self.calls.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.calls.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.calls.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        header = self.calls.horizontalHeader()
        header.setHighlightSections(False)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        for column, width in enumerate((90, 120, 60)):
            self.calls.setColumnWidth(column, width)
        self.calls.currentCellChanged.connect(self._call_selected)
        self.call_detail = QPlainTextEdit()
        self.call_detail.setReadOnly(True)
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(self.calls)
        split.addWidget(self.call_detail)
        split.setSizes([200, 220])
        split.setChildrenCollapsible(False)
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.addWidget(self.call_totals)
        layout.addWidget(split, 1)
        self._calls: list[dict] = []
        self._calls_of: str | None = None
        self._follow = True  # 사용자가 줄을 고르기 전에는 가장 최근 호출을 보여준다
        return box

    # 에이전트 활동 ------------------------------------------------------------

    def show_calls(self) -> None:
        request, calls = self.store.get(self.shown), self.store.calls(self.shown)
        working = self.worker.busy and self.worker.request_id == self.shown
        changed = self._calls_of != self.shown
        self.calls.blockSignals(True)
        if changed:
            self.calls.setRowCount(0)
            self._calls_of, self._follow = self.shown, working
        self.calls.setRowCount(len(calls))
        for row, call in enumerate(calls):
            seconds = "" if call["seconds"] is None else f"{call['seconds']:.0f}초"
            texts = (AGENTS.get(call["agent"], call["agent"]), PURPOSES.get(call["purpose"], call["purpose"]),
                     seconds, summarize(call, working))
            for column, text in enumerate(texts):
                item = self.calls.item(row, column)
                if item is None:
                    item = QTableWidgetItem()
                    self.calls.setItem(row, column, item)
                    if column == 0:
                        item.setForeground(QColor(AGENT_COLOR.get(call["agent"], "gray")))
                if item.text() != text:
                    item.setText(text)
        self._calls = calls
        if calls and (changed or self._follow):
            row = len(calls) - 1 if self._follow else 0
            self.calls.setCurrentCell(row, 0)
            self.calls.scrollToItem(self.calls.item(row, 0))
        self.calls.blockSignals(False)
        self.call_totals.setText(totals(calls, request.visibility))
        self._show_call()

    def _call_selected(self, *_cells) -> None:
        self._follow = False
        self._show_call()

    def _show_call(self) -> None:
        row = self.calls.currentRow()
        text = details(self._calls[row]) if 0 <= row < len(self._calls) else ""
        if text != self.call_detail.toPlainText():  # 바뀌지 않았으면 읽던 위치를 지킨다
            self.call_detail.setPlainText(text)

    # 지난 의뢰와 결과 --------------------------------------------------------

    def _status(self, request) -> tuple[str, str]:
        if self.worker.busy and self.worker.request_id == request.id:
            return WORKING
        if request.status == "cancelled" and any(a.status == "undone" for a in self.store.actions(request.id)):
            return UNDONE
        return STATUS[request.status]

    def refresh(self) -> None:
        selected = {i.data(Qt.ItemDataRole.UserRole) for i in self.history.selectedItems()}
        self.history.blockSignals(True)
        self.history.clear()
        for request in self.store.list():
            icon, name = self._status(request)
            text = _short(" ".join(printable(request.text, keep="\n\t").split()), 60)
            day = f"{request.id[4:6]}.{request.id[6:8]}"
            item = QListWidgetItem(f"{icon}  {text}\n     {day} · {name}")
            item.setData(Qt.ItemDataRole.UserRole, request.id)
            item.setToolTip(html.escape(_short(request.text, 500)))
            self.history.addItem(item)
            if request.id == self.shown:
                self.history.setCurrentItem(item)
        if self.shown in selected:  # 처리 중에 목록을 새로 그려도 여러 개 고른 것을 지킨다
            for row in range(self.history.count()):
                item = self.history.item(row)
                item.setSelected(item.data(Qt.ItemDataRole.UserRole) in selected)
        self.history.blockSignals(False)

    def new_request(self) -> None:
        self.shown = None
        self.history.blockSignals(True)
        self.history.setCurrentItem(None)
        self.history.blockSignals(False)
        self.pages.setCurrentIndex(0)
        self.input.setFocus()

    def show_request(self, rid: str) -> None:
        self.shown = rid
        request, steps, rows = self.store.get(rid), self.store.steps(rid), self.store.actions(rid)
        working = self.worker.busy and self.worker.request_id == rid
        status = request.status
        self.title.setText(_short(printable(request.text, keep="\n\t"), 300))
        where = {"public": "공개", "private": "비공개"}.get(request.visibility)
        attached = [Path(p).name for p in request.options.files] + [request.options.dir or ""]
        self.meta.setText(" · ".join(filter(None, [self._status(request)[1], where, rid, *attached])))
        waiting = next((s.index for s in steps if s.status == "pending"), None)
        self.steps.setText("\n".join(
            f"{'●' if working and s.index == waiting else STEP_ICON[s.status]}  {_short(printable(s.goal), 120)}"
            for s in steps))
        self.steps.setVisible(bool(steps))
        self.activity.setVisible(working)
        self.stop_button.setVisible(working)
        idle = not self.worker.busy
        self.resume_button.setVisible(idle and status == "running")
        # 진행 중에는 되돌리지 않는다. 승인만 하고 시작하지 않은 작업도 되돌릴 것이 없다.
        self.undo_button.setVisible(idle and (status == "applying" or any(
            a.status in ("done", "applying") for a in rows)))
        self.delete_button.setVisible(not working)
        self.open_button.setVisible(not working and status in ("done", "failed", "cancelled"))
        body = "" if status in ("running", "applying") else render_body(request, steps)
        if status == "applying" and not working:
            body = "파일 작업이 중간에 끊겼습니다. **[파일 되돌리기]**를 누르면 옮긴 파일을 원래 자리로 돌려놓습니다."
        self.result.show_markdown(body)
        self.show_calls()
        self.pages.setCurrentIndex(1)

    def open_result(self) -> None:
        try:
            path = write_result(self.results_dir, self.store.get(self.shown), self.store.steps(self.shown))
        except OSError as e:
            return self.notice.setText(f"결과 파일을 저장하지 못했습니다({e.strerror}).")
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def delete_selected(self) -> None:
        rids = [i.data(Qt.ItemDataRole.UserRole) for i in self.history.selectedItems()]
        if not rids:
            return
        busy_note = "처리 중인 의뢰는 지우지 않았습니다. 지우려면 먼저 중단하세요."
        working = self.worker.request_id if self.worker.busy else None
        kept = [rid for rid in rids if rid == working]
        rids = [rid for rid in rids if rid != working]
        if not rids:
            return self.notice.setText(busy_note)
        name = f"의뢰 {len(rids)}개를" if len(rids) > 1 else f"‘{_short(self.store.get(rids[0]).text, 60)}’ 의뢰를"
        message = f"{name} 지울까요?\n기록은 완전히 지워지고, 결과 파일은 휴지통으로 갑니다."
        if any(a.status in ("done", "applying") for rid in rids for a in self.store.actions(rid)):
            message += "\n\n정리한 파일은 지금 자리에 그대로 있지만, 지운 뒤에는 원래대로 되돌릴 수 없습니다."
        if not self.confirm_delete(message):
            return
        self.notice.clear()
        try:
            kept += delete_requests(self.store, rids, self.data_dir, self.results_dir, self.discard)
            if kept:
                self.notice.setText(busy_note)
        except InputError as e:
            self.notice.setText(str(e))
        left = {r.id for r in self.store.list()}
        if self.shown not in left:
            self.new_request()
        self.refresh()

    def confirm_delete(self, message: str) -> bool:
        return self._yes_no(printable(message, keep="\n"))

    @staticmethod
    def discard(path: Path) -> bool:
        moved = QFile.moveToTrash(str(path))
        return moved[0] if isinstance(moved, tuple) else moved

    # 의뢰 입력 --------------------------------------------------------------

    def add_paths(self, paths: list[str]) -> None:
        self.notice.clear()
        for path in paths:
            if os.path.isdir(path):
                self.folder = path
            elif Path(path).suffix.lower() in (".txt", ".md"):
                if path not in self.files:
                    self.files.append(path)
            else:
                self.notice.setText(f"텍스트(.txt)와 마크다운(.md) 파일만 첨부할 수 있습니다: {Path(path).name}")
        self._show_attachments()

    def remove_path(self, path: str) -> None:
        self.files = [f for f in self.files if f != path]
        if self.folder == path:
            self.folder = None
        self._show_attachments()

    def _show_attachments(self) -> None:
        while item := self.chips.takeAt(0):
            if item.widget():
                item.widget().deleteLater()
        for path in self.files + ([self.folder] if self.folder else []):
            name = f"폴더: {path}" if path == self.folder else Path(path).name
            name = self.fontMetrics().elidedText(name, Qt.TextElideMode.ElideMiddle, 420)
            chip = _button(name.replace("&", "&&") + "  ✕", lambda path=path: self.remove_path(path))
            chip.setToolTip(html.escape(f"{path} (누르면 뺍니다)"))
            self.chips.addWidget(chip)
        self.chips.addStretch(1)
        attached = bool(self.files or self.folder)
        self.private.setChecked(attached or self._wants_private)
        self.private.setEnabled(not attached)
        self.private.setToolTip("파일이나 폴더를 넣은 의뢰는 항상 비공개로 처리합니다." if attached else "")

    def pick_files(self) -> None:
        self.add_paths(QFileDialog.getOpenFileNames(self, "첨부할 파일", "", "텍스트와 마크다운 (*.txt *.md)")[0])

    def pick_folder(self) -> None:
        if path := QFileDialog.getExistingDirectory(self, "정리할 폴더"):
            self.add_paths([str(Path(path))])

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()

    def dropEvent(self, event) -> None:  # noqa: N802
        event.setDropAction(Qt.DropAction.CopyAction)
        event.accept()
        self.add_paths([str(Path(u.toLocalFile())) for u in event.mimeData().urls() if u.isLocalFile()])

    # 처리 ------------------------------------------------------------------

    def send(self) -> None:
        if self.worker.busy:
            return self.notice.setText("진행 중인 의뢰가 끝난 뒤에 보낼 수 있습니다.")
        try:
            value = make_request(self.input.toPlainText(), self.files, self.folder, self.private.isChecked())
        except InputError as e:
            return self.notice.setText(str(e))
        self._sent = self.input.toPlainText(), list(self.files), self.folder, self._wants_private
        self._start("run", value)

    def resume(self) -> None:
        self._start("resume", self.shown)

    def undo(self) -> None:
        self._start("undo", self.shown)

    def stop(self) -> None:
        self.worker.stop()
        self.stop_button.setEnabled(False)
        self._on_said("에이전트의 지금 답을 받은 뒤 멈춥니다")

    def _start(self, kind: str, value) -> None:
        self.notice.clear()
        self.send_button.setEnabled(False)
        self.send_button.setText("서버 확인 중…" if kind != "undo" else "되돌리는 중…")
        self.stop_button.setEnabled(kind != "undo")
        self.resume_button.hide()
        self.undo_button.hide()
        self.delete_button.hide()
        self.worker.start(kind, value)

    def _on_started(self, rid: str) -> None:
        if self._sent:
            self._clear_sent(*self._sent)
        self._sent = None
        self.send_button.setText("처리 중…")
        self.shown = rid
        self._on_said("시작합니다")
        self.clock.start()

    def _clear_sent(self, text: str, files: list[str], folder: str | None, private: bool) -> None:
        """기록에 남은 입력만 비운다. 서버를 확인하는 동안 새로 쓰거나 넣은 것은 다음 의뢰를 위해 남긴다."""
        if self.input.toPlainText() == text:
            self.input.clear()
            if self._wants_private == private:
                self._wants_private = False
        self.files = [f for f in self.files if f not in files]
        if self.folder == folder:
            self.folder = None
        self._show_attachments()

    def _on_said(self, message: str) -> None:
        self._activity, self._since = printable(message.strip(), keep="\n\t"), time.monotonic()
        self._show_activity()
        self.refresh()
        if self.shown and self.shown == self.worker.request_id:
            self.show_request(self.shown)

    def _tick(self) -> None:
        self._show_activity()
        if self.shown and self.shown == self.worker.request_id:
            self.show_calls()

    def _show_activity(self) -> None:
        seconds = int(time.monotonic() - self._since)
        self.activity.setText(self._activity + (f"  ({seconds}초)" if seconds >= 3 else ""))

    def _on_finished(self, problem: str) -> None:
        self._sent = None
        self.clock.stop()
        self.send_button.setEnabled(True)
        self.send_button.setText("보내기")
        self.notice.setText(printable(problem))
        self.refresh()
        if self.shown:
            self.show_request(self.shown)
        QApplication.alert(self)

    def ask_user(self, question: str, lines: list[str]) -> bool:
        QApplication.alert(self)
        if lines:
            return ApprovalDialog(self, question, lines).exec() == QDialog.DialogCode.Accepted
        return self._yes_no(question)

    def ask_questions(self, questions: list[str]) -> list[str]:
        QApplication.alert(self)
        dialog = QuestionDialog(self, questions)
        dialog.exec()
        return dialog.answers()

    def _yes_no(self, question: str) -> bool:
        box = QMessageBox(QMessageBox.Icon.Question, "magent", question, parent=self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        yes = box.addButton("예", QMessageBox.ButtonRole.YesRole)
        no = box.addButton("아니요", QMessageBox.ButtonRole.NoRole)
        box.setDefaultButton(no)
        box.setEscapeButton(no)
        box.exec()
        return box.clickedButton() is yes

    # 서버 확인과 종료 ---------------------------------------------------------

    def check_servers(self) -> None:
        self.server.setText("서버 확인 중…")
        self.server_button.setEnabled(False)
        threading.Thread(target=self._check_servers, daemon=True).start()

    def _check_servers(self) -> None:
        try:
            with make_client() as client:
                problems = [f"{c.name}: {c.detail}" for c in self.ready(load_config(), client, True) if not c.ok]
        except ConfigError as e:
            problems = [str(e)]
        except Exception as e:
            problems = [f"확인하지 못했습니다({type(e).__name__})."]
        self.servers_checked.emit("\n".join(problems))

    def _on_servers(self, problem: str) -> None:
        self.server.setText(problem or "서버: 정상")
        self.server_button.setEnabled(True)

    def confirm_close(self) -> bool:
        return self._yes_no("진행 중인 의뢰가 있습니다. 창을 닫을까요?\n나중에 [이어서 하기]로 계속할 수 있습니다.")

    def closeEvent(self, event) -> None:  # noqa: N802
        if self.worker.busy and not self.confirm_close():
            return event.ignore()
        self.worker.stop()
        self.worker.wait_for_files()
        event.accept()

    def shutdown(self) -> None:
        """시험에서 창을 정리한다."""
        self.worker.stop()
        self.worker.join(10)
        self.store.close()
        self.deleteLater()


def run() -> None:
    # 작업 표시줄에서 Python이 아니라 magent로 묶이게 한다.
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("magent")
    app = QApplication(sys.argv)
    window = Window()
    window.show()
    code = app.exec()
    # 에이전트의 답을 기다리는 스레드가 남아 있어도 바로 끝낸다. 의뢰는 이어서 할 수 있다.
    os._exit(code)
