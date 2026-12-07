"""Asynchronous DPI stage selection inside a device's detail view."""
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QFrame, QLabel, QPushButton, QVBoxLayout, QHBoxLayout, QGridLayout, QButtonGroup, QSizePolicy
from icons import font
from jobs import WorkerJob


def dpi_text(xy):
    return str(xy[0]) if xy[0] == xy[1] else f'X {xy[0]} / Y {xy[1]}'


class DpiPanel(QFrame):
    def __init__(self, device, scanner=None):
        super().__init__()
        self.setObjectName('card')
        self.device = device
        self.scanner = scanner
        self.job = None
        self.state = None
        self.buttons = []
        self.group = QButtonGroup(self)
        self.group.setExclusive(False)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 9, 10, 9)
        layout.setSpacing(7)
        header = QHBoxLayout()
        self.current = QLabel('DPI · 待读取')
        self.current.setFont(font(13))
        header.addWidget(self.current, 1)
        self.refresh = QPushButton('读取档位')
        self.refresh.setFont(font(11))
        self.refresh.clicked.connect(self.read)
        header.addWidget(self.refresh)
        layout.addLayout(header)
        self.row = QGridLayout()
        self.row.setSpacing(4)
        layout.addLayout(self.row)
        self.note = QLabel('从鼠标读取雷云保存的 DPI 档位')
        self.note.setObjectName('muted')
        self.note.setFont(font(10))
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        self.initial_read = QTimer(self)
        self.initial_read.setSingleShot(True)
        self.initial_read.timeout.connect(self.read)
        self.initial_read.start(0)

    def render(self):
        for button in self.buttons:
            self.group.removeButton(button)
            self.row.removeWidget(button)
            button.deleteLater()
        self.buttons = []
        self.refresh.setEnabled(self.job is None)
        if not self.state:
            self.current.setText('DPI · 待读取')
            return
        self.current.setText('当前 DPI · ' + dpi_text(self.state['current']))
        columns = 3 if any(x != y for x, y in self.state['stages']) else 5
        for index, xy in enumerate(self.state['stages']):
            button = QPushButton(dpi_text(xy))
            button.setObjectName('powerChoice')
            button.setFont(font(11))
            button.setMinimumSize(0, 27)
            button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            button.setCheckable(True)
            button.setChecked(self.state['current'] == xy)
            button.setEnabled(self.job is None)
            button.setToolTip(f'第 {index + 1} 档 · ' + dpi_text(xy) + ' DPI')
            button.setAccessibleName(button.toolTip())
            button.clicked.connect(lambda checked, i=index: self.apply(i))
            self.group.addButton(button)
            self.row.addWidget(button, index // columns, index % columns)
            self.buttons.append(button)

    def read(self):
        self.start({'operation': 'razer-dpi-read', 'identity': self.device.identity})

    def apply(self, index):
        if self.state is None:
            return
        self.start({'operation': 'razer-dpi-set', 'identity': self.device.identity,
                    'index': index, 'expected_stages': self.state['stages']})
        # A click only requests the setting. Mark it selected after readback.
        self.render()

    def start(self, request):
        if self.job:
            return
        if self.scanner and (self.scanner.busy or self.scanner.research_active):
            self.note.setText('设备正在查询，请稍后点击读取档位')
            return
        if self.scanner:
            self.scanner.research_active = True
        self.job = WorkerJob(request, 10000, self)
        self.job.finished.connect(self.finished)
        self.render()
        self.note.setText('正在设置并回读 DPI…' if request['operation'] == 'razer-dpi-set' else '正在读取当前 DPI 与档位…')
        self.job.start()

    def finished(self, result):
        self.job = None
        if self.scanner:
            self.scanner.research_active = False
        if result.get('ok') and isinstance(result.get('dpi'), dict):
            self.state = result['dpi']
            self.note.setText('雷云档位 · 点击切换，设置后由鼠标回读确认')
        else:
            self.state = None
            self.note.setText(result.get('user_message') or result.get('error') or 'DPI 读取失败，请重新读取')
        self.render()

    def shutdown(self):
        self.initial_read.stop()
        if self.job:
            job, self.job = self.job, None
            job.finished.disconnect(self.finished)
            job.cancel()
            if self.scanner:
                self.scanner.research_active = False
