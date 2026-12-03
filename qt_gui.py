from __future__ import annotations
import codecs
import os
import re
import shutil
import sys
import tempfile
import uuid
from pathlib import Path
from PySide6.QtCore import Qt, QTimer, QProcess, QProcessEnvironment, QUrl, QRectF, QPointF, QLibraryInfo, QTranslator
from PySide6.QtGui import QFont, QDesktopServices, QIcon, QColor, QPalette, QTextCursor, QPainter, QPen
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QFormLayout, QLabel, QPushButton, QLineEdit, QComboBox, QCheckBox, QPlainTextEdit, QTableWidget, QTableWidgetItem, QHeaderView, QAbstractItemView, QStackedWidget, QFrame, QFileDialog, QMessageBox, QProgressBar, QScrollArea, QSizePolicy, QStyle, QStyleOptionButton, QStyleOptionComboBox)
from gui import ROOT, CONFIG, FORMATS, MODELS, load_config, build_command
from stt_terms import atomic, load, as_lines, parse_lines

PALETTES = {
    'light': ('#f4f6fa','#ffffff','#eaf0f8','#172236','#596b82','#dce3ed','#245bd5','#1947b5','#ffffff','#dfe9ff','#c63c46'),
    'dark': ('#111722','#1a2331','#151e2b','#eaf0fa','#a2b1c7','#303d50','#779bff','#95b1ff','#111722','#293b60','#fb8790')
}


def stylesheet(theme):
    bg,panel,side,fg,muted,border,accent,hover,onaccent,selection,danger=PALETTES.get(theme,PALETTES['light'])
    return f'''
QWidget {{ color: {fg}; font-family: "Segoe UI", sans-serif; font-size: 13px; }}
QMainWindow, QWidget#canvas, QScrollArea, QWidget#page {{ background: {bg}; }}
QFrame#sidebar {{ background: {side}; border-right: 1px solid {border}; }}
QFrame#card, QFrame#logpanel {{ background: {panel}; border: 1px solid {border}; border-radius: 12px; }}
QLabel#brand {{ font-size: 25px; font-weight: 750; }}
QLabel#heading {{ font-size: 29px; font-weight: 700; }}
QLabel#section {{ font-size: 16px; font-weight: 650; }}
QLabel#metric {{ font-size: 24px; font-weight: 700; }}
QLabel#muted {{ color: {muted}; }}
QLabel#eyebrow {{ color: {muted}; font-size: 11px; font-weight: 650; }}
QLabel#status {{ color: {accent}; font-weight: 650; }}
QLabel#timer {{ font-size: 37px; font-weight: 700; }}
QPushButton {{ background: {panel}; border: 1px solid {border}; border-radius: 8px; padding: 9px 13px; font-weight: 550; }}
QPushButton:hover {{ background: {selection}; border-color: {accent}; }}
QPushButton:focus, QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus {{ border: 1px solid {accent}; }}
QPushButton:disabled {{ color: {muted}; background: {bg}; border-color: {border}; }}
QPushButton#primary {{ background: {accent}; color: {onaccent}; border: 1px solid {accent}; font-weight: 650; }}
QPushButton#primary:hover {{ background: {hover}; }}
QPushButton#primary:disabled {{ background: {bg}; color: {muted}; border-color: {border}; }}
QPushButton#stop {{ color: {danger}; }}
QPushButton#nav {{ text-align: left; padding: 12px 14px; background: transparent; border: 1px solid transparent; }}
QPushButton#nav:hover, QPushButton#nav:checked {{ background: {selection}; color: {accent}; }}
QLineEdit, QComboBox, QPlainTextEdit {{ background: {panel}; border: 1px solid {border}; border-radius: 7px; padding: 7px; selection-background-color: {accent}; selection-color: {onaccent}; }}
QComboBox {{ padding: 8px 34px 8px 11px; min-height: 20px; }}
QComboBox:hover {{ border-color: {accent}; }}
QComboBox::drop-down {{ subcontrol-origin: padding; subcontrol-position: top right; width: 32px; border: 0; background: transparent; }}
QComboBox::down-arrow {{ image: none; width: 0; height: 0; }}
QComboBox:disabled, QLineEdit:disabled {{ color: {muted}; background: {bg}; }}
QComboBox QAbstractItemView {{ background: {panel}; selection-background-color: {selection}; selection-color: {fg}; border: 1px solid {border}; border-radius: 7px; padding: 4px; outline: 0; }}
QComboBox QAbstractItemView::item {{ min-height: 29px; padding: 4px 9px; }}
QCheckBox {{ spacing: 10px; padding: 5px 0; }}
QCheckBox#switch::indicator {{ width: 38px; height: 22px; image: none; background: transparent; border: none; }}
QCheckBox:disabled {{ color: {muted}; }}
QTableWidget {{ background: {panel}; alternate-background-color: {bg}; border: 1px solid {border}; border-radius: 8px; gridline-color: {border}; selection-background-color: {selection}; selection-color: {fg}; }}
QHeaderView::section {{ background: {side}; color: {muted}; padding: 8px; border: none; font-weight: 650; }}
QProgressBar {{ background: {side}; border: 0; border-radius: 5px; min-height: 9px; max-height: 9px; }}
QProgressBar::chunk {{ background: {accent}; border-radius: 5px; }}
QScrollArea {{ border: none; }}
QScrollBar:vertical {{ background: {bg}; width: 10px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {border}; border-radius: 5px; min-height: 22px; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
'''


def label(text, name=None):
    w=QLabel(text)
    if name: w.setObjectName(name)
    return w


def card(title=None, subtitle=None):
    w=QFrame(); w.setObjectName('card'); layout=QVBoxLayout(w); layout.setContentsMargins(18,16,18,16); layout.setSpacing(12)
    if title: layout.addWidget(label(title,'section'))
    if subtitle:
        l=label(subtitle,'muted'); l.setWordWrap(True); layout.addWidget(l)
    return w,layout


def horizontal(*widgets):
    layout=QHBoxLayout(); layout.setSpacing(8)
    for w in widgets: layout.addWidget(w)
    return layout


class ModernCombo(QComboBox):
    def paintEvent(self,event):
        super().paintEvent(event)
        opt=QStyleOptionComboBox(); self.initStyleOption(opt)
        rect=self.style().subControlRect(QStyle.ComplexControl.CC_ComboBox,opt,QStyle.SubControl.SC_ComboBoxArrow,self)
        center=rect.center() if rect.isValid() else self.rect().center()
        x=rect.center().x() if rect.isValid() else self.width()-16
        y=center.y(); painter=QPainter(self); painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        ink=self.palette().color(QPalette.ColorRole.Text); ink.setAlpha(220 if self.isEnabled() else 100)
        pen=QPen(ink); pen.setWidthF(1.7); pen.setCapStyle(Qt.PenCapStyle.RoundCap); painter.setPen(pen)
        painter.drawLine(QPointF(x-4,y-2),QPointF(x,y+2)); painter.drawLine(QPointF(x,y+2),QPointF(x+4,y-2)); painter.end()

    def value(self): return self.currentData() if self.currentData() is not None else self.currentText()
    def set_value(self,value):
        index=self.findData(value)
        if index>=0: self.setCurrentIndex(index)
        else: self.setCurrentText(value)


class Switch(QCheckBox):
    def __init__(self,text=''):
        super().__init__(text); self.setObjectName('switch'); self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self,event):
        super().paintEvent(event)
        opt=QStyleOptionButton(); self.initStyleOption(opt)
        rect=self.style().subElementRect(QStyle.SubElement.SE_CheckBoxIndicator,opt,self)
        track=QRectF(rect.adjusted(1,2,-1,-2)); radius=track.height()/2
        palette=self.palette(); active=palette.color(QPalette.ColorRole.Highlight); inactive=palette.color(QPalette.ColorRole.Mid)
        painter=QPainter(self); painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setOpacity(1.0 if self.isEnabled() else 0.45)
        painter.setPen(Qt.PenStyle.NoPen); painter.setBrush(active if self.isChecked() else inactive); painter.drawRoundedRect(track,radius,radius)
        diameter=track.height()-6; x=track.right()-3-diameter if self.isChecked() else track.left()+3
        painter.setBrush(QColor('#ffffff')); painter.drawEllipse(QRectF(x,track.top()+3,diameter,diameter))
        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush); focus_pen=QPen(active); focus_pen.setWidth(1); painter.setPen(focus_pen); painter.drawRoundedRect(track.adjusted(-1,-1,1,1),radius+1,radius+1)
        painter.end()


class DropTable(QTableWidget):
    def __init__(self, callback):
        super().__init__(0,2); self.callback=callback; self.setAcceptDrops(True); self.viewport().setAcceptDrops(True); self.setDragDropMode(QAbstractItemView.DragDropMode.DropOnly)
    def dragEnterEvent(self,event):
        if event.mimeData().hasUrls(): event.acceptProposedAction()
        else: event.ignore()
    def dragMoveEvent(self,event):
        if event.mimeData().hasUrls(): event.acceptProposedAction()
        else: event.ignore()
    def dropEvent(self,event):
        if event.mimeData().hasUrls():
            self.callback([u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]); event.acceptProposedAction()
        else: event.ignore()


class Window(QMainWindow):
    def __init__(self):
        super().__init__(); self.cfg=load_config(CONFIG); self.uk=self.cfg['locale']=='uk'; self.fields={}; self.formats={}; self.nav=[]; self.actions=[]; self.pending=[]; self.batch=False; self.current=None; self.mode=None; self.stop_file=None; self.decoder=None; self.buffer=''; self.session=None; self.log_lines=[]; self.log_open=False
        self.setWindowTitle('Sovereign Transcription Toolkit 7.0.1'); self.resize(1280,850); self.setMinimumSize(950,680)
        self.proc=QProcess(self); self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels); self.proc.readyReadStandardOutput.connect(self.read_output); self.proc.finished.connect(self.finished); self.proc.errorOccurred.connect(self.process_error)
        self.gpu=QProcess(self); self.gpu.finished.connect(self.gpu_finished)
        root=QWidget(); root.setObjectName('canvas'); self.setCentralWidget(root); outer=QHBoxLayout(root); outer.setContentsMargins(0,0,0,0); outer.setSpacing(0)
        side=QFrame(); side.setObjectName('sidebar'); side.setFixedWidth(220); sl=QVBoxLayout(side); sl.setContentsMargins(16,22,16,18); sl.setSpacing(7)
        brand=label('Sovereign','brand'); sl.addWidget(brand); sl.addWidget(label('Transcription Toolkit','section')); sl.addWidget(label('7.0.1','eyebrow')); sl.addSpacing(23)
        self.stack=QStackedWidget(); self.titles=[self.t('Огляд','Overview'),self.t('Файли','Files'),'LIVE',self.t('Словник','Vocabulary'),self.t('Результати','Results'),self.t('Налаштування','Settings')]
        icons=[QStyle.StandardPixmap.SP_ComputerIcon,QStyle.StandardPixmap.SP_FileIcon,QStyle.StandardPixmap.SP_MediaPlay,QStyle.StandardPixmap.SP_FileDialogDetailedView,QStyle.StandardPixmap.SP_DirIcon,QStyle.StandardPixmap.SP_FileDialogContentsView]
        for i,name in enumerate(self.titles):
            b=self.button(name,lambda checked=False,i=i:self.navigate(i),name='nav'); b.setCheckable(True); b.setIcon(self.style().standardIcon(icons[i])); sl.addWidget(b); self.nav.append(b)
        sl.addStretch(); sl.addWidget(label(self.t('Локальна обробка','Local processing'),'eyebrow')); l=label(self.t('Без платних API','No paid APIs'),'muted'); sl.addWidget(l); outer.addWidget(side)
        main=QVBoxLayout(); main.setContentsMargins(24,19,24,15); main.setSpacing(12); outer.addLayout(main,1)
        top=QHBoxLayout(); self.page_title=label('','heading'); top.addWidget(self.page_title); top.addStretch(); self.status=label(self.t('Готово','Ready'),'status'); top.addWidget(self.status); self.theme_button=self.button('◐',self.toggle_theme); self.theme_button.setToolTip(self.t('Змінити тему','Toggle theme')); top.addWidget(self.theme_button); main.addLayout(top)
        self.resources=label('SSD —  ·  GPU —','muted'); main.addWidget(self.resources)
        for page in (self.dashboard(),self.files_page(),self.live_page(),self.vocab_page(),self.results_page(),self.settings_page()):
            scroll=QScrollArea(); scroll.setWidgetResizable(True); scroll.setWidget(page); self.stack.addWidget(scroll)
        main.addWidget(self.stack,1)
        self.log_frame,self.log_layout=card(); self.log_frame.setObjectName('logpanel'); self.log_layout.setContentsMargins(12,8,12,8)
        bar=QHBoxLayout(); self.log_toggle=self.button(self.t('Журнал  ▾','Activity log  ▾'),self.toggle_log); bar.addWidget(self.log_toggle); self.progress=QProgressBar(); self.progress.setRange(0,100); self.progress.setTextVisible(False); bar.addWidget(self.progress,1); self.progress_label=label('—','muted'); bar.addWidget(self.progress_label); self.log_layout.addLayout(bar)
        self.log_body=QWidget(); ll=QVBoxLayout(self.log_body); ll.setContentsMargins(0,0,0,0); tools=QHBoxLayout(); self.filter=ModernCombo(); self.filter.addItem(self.t('Усі','All'),'All'); self.filter.addItem(self.t('Інформація','Info'),'INFO'); self.filter.addItem(self.t('Попередження','Warnings'),'WARNING'); self.filter.addItem(self.t('Помилки','Errors'),'ERROR'); self.filter.currentTextChanged.connect(self.render_log); tools.addWidget(self.filter); tools.addStretch(); tools.addWidget(self.button(self.t('Копіювати','Copy'),lambda:QApplication.clipboard().setText(self.log.toPlainText()))); tools.addWidget(self.button(self.t('Експорт','Export'),self.export_log)); tools.addWidget(self.button(self.t('Очистити','Clear'),self.clear_log)); ll.addLayout(tools)
        self.log=QPlainTextEdit(); self.log.setReadOnly(True); self.log.setMaximumBlockCount(3000); self.log.setMinimumHeight(120); self.log.setMaximumHeight(180); ll.addWidget(self.log); self.log_layout.addWidget(self.log_body); self.log_body.hide(); main.addWidget(self.log_frame)
        self.navigate(0); self.apply_theme(); self.refresh_vocab(); self.refresh_resources(); self.timer=QTimer(self); self.timer.timeout.connect(self.refresh_resources); self.timer.start(8000)
        self.set_busy(False)

    def t(self,uk,en): return uk if self.uk else en
    def button(self,text,callback,name=None,guard=False):
        b=QPushButton(text); b.clicked.connect(callback)
        if name: b.setObjectName(name)
        if guard: self.actions.append(b)
        return b
    def page(self):
        w=QWidget(); w.setObjectName('page'); l=QVBoxLayout(w); l.setContentsMargins(1,1,1,1); l.setSpacing(14); return w,l
    def field(self,layout,title,key,choices=None):
        value=self.cfg[key]
        if isinstance(value,bool):
            w=Switch(title); w.setChecked(value); layout.addRow(w)
        elif choices:
            w=ModernCombo()
            for choice in choices: w.addItem(self.choice_label(key,choice),choice)
            if value not in choices: value=choices[0]
            w.set_value(value); layout.addRow(title,w)
        else:
            w=QLineEdit(value); layout.addRow(title,w)
        self.fields[key]=w; return w
    def choice_label(self,key,value):
        if key=='locale': return {'en':'English','uk':'Українська'}.get(value,value)
        pairs={'auto':('Автоматично','Automatic'),'multilingual':('Багатомовний','Multilingual'),'preset':('За профілем','Preset default'),'on':('Увімкнено','On'),'off':('Вимкнено','Off'),'light':('Світла','Light'),'dark':('Темна','Dark'),'system':('Системний звук','System audio'),'mic':('Мікрофон','Microphone'),'both':('Обидва джерела','Both sources'),'fast':('Швидкий','Fast'),'balanced':('Збалансований','Balanced'),'accurate':('Точний','Accurate'),'meeting':('Зустріч','Meeting'),'conference':('Конференція','Conference'),'evidence':('Доказовий','Evidence'),'uk':('Українська','Ukrainian'),'en':('Англійська','English'),'ru':('Російська','Russian'),'pl':('Польська','Polish'),'de':('Німецька','German'),'fr':('Французька','French'),'es':('Іспанська','Spanish')}
        if value in pairs: return self.t(*pairs[value])
        return value.upper() if value in ('cpu','cuda') else value
    def form(self,layout):
        f=QFormLayout(); f.setSpacing(9); f.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow); layout.addLayout(f); return f
    def navigate(self,i):
        self.stack.setCurrentIndex(i); self.page_title.setText(self.titles[i]); [b.setChecked(j==i) for j,b in enumerate(self.nav)]
        if i==4: self.refresh_results()
    def dashboard(self):
        w,l=self.page(); hero,h=card(self.t('Робочий простір','Your workspace'),self.t('Транскрибування аудіо й відео на твоєму комп’ютері.','Transcribe audio and video on your own computer.'))
        h.addLayout(horizontal(self.button(self.t('＋  Додати файли','＋  Add files'),self.dashboard_files,'primary',True),self.button(self.t('●  Відкрити LIVE','●  Open LIVE'),lambda:self.navigate(2)))); l.addWidget(hero)
        grid=QGridLayout(); grid.setSpacing(12)
        for i,(title,value,desc) in enumerate([(self.t('Завдання','Tasks'),'—',self.t('Файли у черзі','Items in queue')),('GPU','—',self.t('Навантаження / VRAM','Utilisation / VRAM')),('SSD','—',self.t('Вільне місце','Free storage'))]):
            c,cl=card(title); metric=label(value,'metric'); cl.addWidget(metric); cl.addWidget(label(desc,'muted')); grid.addWidget(c,0,i)
            if i==0: self.queue_metric=metric; metric.setText('0')
            elif i==1: self.gpu_metric=metric
            else: self.disk_metric=metric
        l.addLayout(grid); quick,q=card(self.t('Швидкі дії','Quick actions')); q.addLayout(horizontal(self.button(self.t('Результати','Results'),lambda:self.navigate(4)),self.button(self.t('Словник','Vocabulary'),lambda:self.navigate(3)),self.button('Doctor',lambda:self.start('doctor'),guard=True))); l.addWidget(quick); l.addStretch(); return w
    def dashboard_files(self): self.navigate(1); self.choose_files()
    def files_page(self):
        w,l=self.page(); box=QHBoxLayout(); box.setSpacing(14); left,ll=card(self.t('Черга файлів','File queue'),self.t('Перетягни аудіо, відео або папки сюди.','Drop audio, video or folders here.')); box.addWidget(left,3)
        ll.addLayout(horizontal(self.button(self.t('＋ Файли','＋ Files'),self.choose_files,guard=True),self.button(self.t('＋ Папка','＋ Folder'),self.choose_folder,guard=True),self.button(self.t('Вилучити','Remove'),self.remove_items,guard=True)))
        self.table=DropTable(self.add_items); self.table.setHorizontalHeaderLabels([self.t('Файл / папка','File / folder'),self.t('Стан','Status')]); self.table.horizontalHeader().setSectionResizeMode(0,QHeaderView.ResizeMode.Stretch); self.table.horizontalHeader().setSectionResizeMode(1,QHeaderView.ResizeMode.ResizeToContents); self.table.verticalHeader().hide(); self.table.setAlternatingRowColors(True); self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows); self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers); self.table.setMinimumHeight(230); ll.addWidget(self.table,1)
        self.batch_start=self.button(self.t('▶  Обробити чергу','▶  Process queue'),self.start_batch,'primary',True); self.batch_stop=self.button(self.t('Зупинити чергу','Stop queue'),self.stop_batch,'stop'); ll.addLayout(horizontal(self.batch_start,self.batch_stop))
        right,rl=card(self.t('Розпізнавання','Transcription')); box.addWidget(right,2); f=self.form(rl)
        self.field(f,self.t('Профіль','Preset'),'preset',('fast','balanced','accurate','meeting','conference','evidence')); self.field(f,self.t('Модель','Model'),'model',MODELS); self.field(f,self.t('Мова','Language'),'language',('auto','multilingual','uk','en','ru','pl','de','fr','es')); self.field(f,self.t('Пристрій','Device'),'device',('auto','cuda','cpu')); self.field(f,self.t('Діаризація','Diarization'),'diarize',('preset','on','off')); self.field(f,self.t('Спікери (необов.)','Speakers (optional)'),'speakers'); self.field(f,self.t('Відновлювати кеш','Resume cache'),'resume'); self.field(f,self.t('Вкладені папки','Recursive folders'),'recursive'); self.field(f,self.t('Використовувати словник','Use vocabulary'),'vocab'); rl.addStretch(); l.addLayout(box,1); return w
    def live_page(self):
        w,l=self.page(); top,tl=card(self.t('Запис наживо','Live recording'),self.t('Системний звук, мікрофон або обидва джерела.','System audio, microphone or both.')); row=QHBoxLayout(); self.clock=label('00:00:00','timer'); row.addWidget(self.clock); row.addStretch(); self.live_start=self.button(self.t('●  Почати запис','●  Start recording'),lambda:self.start('live'),'primary',True); self.live_stop=self.button(self.t('■  Завершити','■  Stop'),self.stop_live,'stop'); row.addWidget(self.live_start); row.addWidget(self.live_stop); tl.addLayout(row); self.level=QProgressBar(); self.level.setRange(0,60); self.level.setTextVisible(False); self.level_text=label('— dBFS','muted'); tl.addLayout(horizontal(self.level,self.level_text)); l.addWidget(top)
        cols=QHBoxLayout(); a,al=card(self.t('Чорновий текст','Live draft')); self.live_text=QPlainTextEdit(); self.live_text.setReadOnly(True); self.live_text.setPlaceholderText(self.t('Текст з’явиться після початку запису.','Text appears when recording starts.')); self.live_text.setMinimumHeight(230); al.addWidget(self.live_text,1); al.addLayout(horizontal(self.button(self.t('Копіювати текст','Copy text'),lambda:QApplication.clipboard().setText(self.live_text.toPlainText())),self.button(self.t('Папка запису','Session folder'),self.open_session))); cols.addWidget(a,3)
        b,bl=card(self.t('Параметри LIVE','LIVE options')); f=self.form(bl); self.field(f,self.t('Джерело','Source'),'source',('system','mic','both')); self.field(f,self.t('Модель LIVE','LIVE model'),'live_model',MODELS[1:]); self.field(f,self.t('Пристрій','Device'),'live_device',('auto','cuda','cpu')); self.field(f,self.t('Блок, с','Chunk, s'),'live_chunk'); self.field(f,self.t('Перекриття, с','Overlap, s'),'live_overlap'); self.field(f,'Beam','live_beam'); self.field(f,self.t('Ліміт, с (0 = ∞)','Limit, s (0 = ∞)'),'live_duration'); self.field(f,'System ID','system_device'); self.field(f,'Mic ID','mic_device'); self.field(f,self.t('Фінальна транскрипція','Final transcription'),'final'); hint=label(self.t('Фінальна модель, мова і спікери — у розділі «Файли».','Final model, language and speakers: Files.'),'muted'); hint.setWordWrap(True); bl.addWidget(hint); bl.addStretch(); cols.addWidget(b,2); l.addLayout(cols,1); return w
    def vocab_page(self):
        w,l=self.page(); c,cl=card(self.t('Власний словник','Custom vocabulary'),self.t('Правильний термін = помилковий варіант | інший варіант. Один термін на рядок.','Correct term = incorrect variant | another variant. One term per line.')); self.vocab=QPlainTextEdit(); self.vocab.setPlaceholderText('Canonical = Alias | Alternative'); cl.addWidget(self.vocab,1); self.vocab_status=label('','muted'); cl.addLayout(horizontal(self.button(self.t('Зберегти','Save'),self.save_vocab,'primary'),self.button(self.t('Перезавантажити','Reload'),self.reload_vocab),self.button(self.t('Застосувати до результатів','Apply to results'),self.apply_vocab,guard=True))); cl.addWidget(self.vocab_status); l.addWidget(c,1); return w
    def results_page(self):
        w,l=self.page(); c,cl=card(self.t('Бібліотека транскриптів','Transcript library'),self.t('Відкривай HTML-редактор або папку запису.','Open the HTML editor or recording folder.')); self.results=QTableWidget(0,2); self.results.setHorizontalHeaderLabels([self.t('Транскрипт','Transcript'),self.t('Формат','Format')]); self.results.horizontalHeader().setSectionResizeMode(0,QHeaderView.ResizeMode.Stretch); self.results.horizontalHeader().setSectionResizeMode(1,QHeaderView.ResizeMode.ResizeToContents); self.results.verticalHeader().hide(); self.results.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows); self.results.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers); self.results.cellDoubleClicked.connect(lambda *_:self.open_result()); cl.addLayout(horizontal(self.button(self.t('Оновити список','Refresh'),self.refresh_results),self.button(self.t('Відкрити','Open'),self.open_result,'primary'),self.button(self.t('Папка результатів','Output folder'),self.open_output),self.button(self.t('Перегенерувати HTML','Rebuild HTML'),lambda:self.start('rebuild'),guard=True))); cl.addWidget(self.results,1); l.addWidget(c,1); return w
    def settings_page(self):
        w,l=self.page(); c,cl=card(self.t('Зберігання та інтерфейс','Storage and appearance')); f=self.form(cl); self.field(f,self.t('Папка результатів','Output folder'),'output'); cl.addWidget(self.button(self.t('Вибрати папку','Choose folder'),self.choose_output)); self.field(f,self.t('Тема','Theme'),'theme',('light','dark')).currentTextChanged.connect(lambda _:self.apply_theme()); self.field(f,self.t('Мова GUI (після перезапуску)','GUI language (after restart)'),'locale',('en','uk')); l.addWidget(c)
        row=QHBoxLayout(); a,al=card(self.t('Обчислення','Compute')); f=self.form(al); self.field(f,self.t('Тип обчислень','Compute type'),'compute',('auto','float16','float32','int8','int8_float16')); self.field(f,self.t('Batch (0 = авто)','Batch (0 = auto)'),'batch'); self.field(f,self.t('Вікно мови LIVE, с','LIVE language window, s'),'live_language_window'); self.field(f,self.t('Офлайн-режим','Offline mode'),'offline'); al.addStretch(); row.addWidget(a,1); b,bl=card(self.t('Формати експорту','Export formats')); g=QGridLayout(); bl.addLayout(g)
        for i,k in enumerate(FORMATS):
            cb=Switch(k.upper()); cb.setChecked(k in self.cfg['formats'].split(',')); self.formats[k]=cb; g.addWidget(cb,i//3,i%3)
        bl.addStretch(); row.addWidget(b,1); l.addLayout(row); d,dl=card(self.t('Діагностика','Diagnostics')); dl.addLayout(horizontal(self.button('Doctor',lambda:self.start('doctor'),guard=True),self.button(self.t('Аудіопристрої','Devices'),lambda:self.start('devices'),guard=True),self.button(self.t('Аудит диска','Disk audit'),lambda:self.start('audit'),guard=True))); l.addWidget(d); l.addWidget(self.button(self.t('Зберегти налаштування','Save settings'),self.save_settings,'primary')); l.addStretch(); return w

    def values(self):
        v=self.cfg.copy()
        for k,w in self.fields.items(): v[k]=w.isChecked() if isinstance(w,QCheckBox) else w.value() if isinstance(w,ModernCombo) else w.text()
        v['formats']=','.join(k for k,w in self.formats.items() if w.isChecked()); return v
    def save_settings(self):
        try:
            values=self.values(); atomic(CONFIG,values)
            self.status.setText(self.t('Збережено · перезапустіть для зміни мови','Saved · restart to change language') if values['locale']!=('uk' if self.uk else 'en') else self.t('Збережено','Saved')); return True
        except (OSError,ValueError) as e: self.error(e); return False
    def toggle_theme(self):
        w=self.fields['theme']; w.set_value('dark' if w.value()=='light' else 'light')
    def apply_theme(self):
        theme=self.fields['theme'].value(); colors=PALETTES[theme]; p=QPalette(); p.setColor(QPalette.ColorRole.Window,QColor(colors[0])); p.setColor(QPalette.ColorRole.Base,QColor(colors[1])); p.setColor(QPalette.ColorRole.WindowText,QColor(colors[3])); p.setColor(QPalette.ColorRole.Text,QColor(colors[3])); p.setColor(QPalette.ColorRole.ButtonText,QColor(colors[3])); p.setColor(QPalette.ColorRole.Button,QColor(colors[1])); p.setColor(QPalette.ColorRole.Mid,QColor('#8794a8' if theme=='light' else '#536176')); p.setColor(QPalette.ColorRole.Highlight,QColor(colors[6])); p.setColor(QPalette.ColorRole.HighlightedText,QColor(colors[8])); QApplication.instance().setPalette(p); self.setStyleSheet(stylesheet(theme))
    def error(self,e): QMessageBox.critical(self,'Sovereign Transcription Toolkit',str(e))
    def choose_files(self):
        files,_=QFileDialog.getOpenFileNames(self,self.t('Додати файли','Add files'),str(ROOT/'input'),'Media (*.wav *.mp3 *.m4a *.mp4 *.mkv *.aac *.flac *.ogg *.opus *.webm *.mov *.avi *.wma *.aiff *.m4v *.ts);;All files (*)'); self.add_items(files)
    def choose_folder(self):
        p=QFileDialog.getExistingDirectory(self,self.t('Вибрати папку','Choose folder'),str(ROOT/'input')); self.add_items([p] if p else [])
    def add_items(self,items):
        if self.mode or self.batch: return
        existing={self.table.item(i,0).data(Qt.ItemDataRole.UserRole) for i in range(self.table.rowCount())}
        for p in items:
            if not p: continue
            path=str((ROOT/Path(p)).resolve())
            if path in existing: continue
            existing.add(path); i=self.table.rowCount(); self.table.insertRow(i); item=QTableWidgetItem(Path(path).name or path); item.setData(Qt.ItemDataRole.UserRole,path); item.setToolTip(path); self.table.setItem(i,0,item); self.table.setItem(i,1,QTableWidgetItem(self.t('Очікує','Queued'))); self.pending.append(path)
        self.queue_metric.setText(str(len(self.pending)))
    def remove_items(self):
        if self.mode or self.batch: return
        for i in sorted({x.row() for x in self.table.selectedIndexes()},reverse=True):
            path=self.table.item(i,0).data(Qt.ItemDataRole.UserRole); self.pending=[p for p in self.pending if p!=path]; self.table.removeRow(i)
        self.queue_metric.setText(str(len(self.pending)))
    def mark(self,path,state):
        for i in range(self.table.rowCount()):
            if self.table.item(i,0).data(Qt.ItemDataRole.UserRole)==path: self.table.item(i,1).setText(state)
    def start_batch(self):
        if self.mode or self.batch: return
        if not self.pending:
            if self.table.rowCount(): self.pending=[self.table.item(i,0).data(Qt.ItemDataRole.UserRole) for i in range(self.table.rowCount())]
            else: self.add_items([self.cfg['input']])
        self.batch=True; self.next_batch()
    def next_batch(self):
        if not self.batch or not self.pending:
            self.batch=False; self.set_busy(False); return
        p=self.pending.pop(0); self.queue_metric.setText(str(len(self.pending))); self.mark(p,self.t('Обробка','Running'))
        if not self.start('batch',p): self.pending.insert(0,p); self.queue_metric.setText(str(len(self.pending))); self.mark(p,self.t('Помилка запуску','Launch failed')); self.batch=False; self.set_busy(False)
    def stop_batch(self):
        self.batch=False; self.batch_stop.setEnabled(False); self.status.setText(self.t('Зупинка після файлу','Stop after current item'))
    def set_busy(self,busy):
        for a in self.actions: a.setEnabled(not busy)
        self.batch_stop.setEnabled(busy and self.batch); self.live_stop.setEnabled(busy and self.mode=='live' and self.stop_file is not None and not self.stop_file.exists())
        for w in self.fields.values(): w.setEnabled(not busy or w is self.fields.get('theme'))
        for w in self.formats.values(): w.setEnabled(not busy)
        self.table.setAcceptDrops(not busy); self.table.viewport().setAcceptDrops(not busy)
    def start(self,mode,path=None):
        if self.mode or (self.batch and mode!='batch'): return False
        try:
            v=self.values()
            if mode in ('batch','live') and v['vocab'] and self.vocab.document().isModified() and not self.save_vocab(): return False
            stop=Path(tempfile.gettempdir())/f'stt-stop-{uuid.uuid4().hex}'
            if mode=='apply': cmd=[sys.executable,'-u',str(ROOT/'stt_terms.py'),'apply',v['output']]
            elif mode=='rebuild': cmd=[sys.executable,'-u',str(ROOT/'rebuild_html.py'),v['output']]
            else: cmd=build_command(v,mode,path,stop)
            if not self.save_settings(): return False
            self.mode=mode; self.current=path; self.stop_file=stop if mode=='live' else None; self.decoder=codecs.getincrementaldecoder('utf-8')('replace'); self.buffer=''; self.progress.setValue(0); self.progress_label.setText('—'); self.status.setText(self.t('Виконується','Running')+' · '+mode)
            if mode=='live': self.live_text.clear(); self.clock.setText('00:00:00'); self.level.setValue(0); self.level_text.setText('— dBFS'); self.session=None
            else:
                if not self.log_open: self.toggle_log()
            env=QProcessEnvironment.systemEnvironment(); env.insert('PYTHONUTF8','1'); env.insert('PYTHONUNBUFFERED','1'); self.proc.setProcessEnvironment(env); self.proc.setWorkingDirectory(str(ROOT)); self.set_busy(True); self.proc.start(cmd[0],cmd[1:]); return True
        except Exception as e: self.mode=None; self.set_busy(False); self.error(e); return False
    def stop_live(self):
        if self.mode=='live' and self.stop_file:
            try: self.stop_file.touch(); self.live_stop.setEnabled(False); self.status.setText(self.t('Завершення запису…','Finalising recording…'))
            except OSError as e: self.error(e)
    def read_output(self):
        data=bytes(self.proc.readAllStandardOutput())
        if not self.decoder: return
        self.buffer+=self.decoder.decode(data); lines=self.buffer.split('\n'); self.buffer=lines.pop()
        for line in lines: self.handle_line(line.rstrip('\r'))
    def handle_line(self,line):
        self.log_lines.append(line); self.log_lines=self.log_lines[-10000:]
        if self.matches_filter(line): self.log.appendPlainText(line)
        if self.mode=='live' and re.match(r'^\[\d+:\d+:\d+\]',line): self.live_text.appendPlainText(line)
        m=re.search(r'ASR\+align\s+([\d.]+)%',line)
        if m: n=min(100,int(float(m.group(1)))); self.progress.setValue(n); self.progress_label.setText(f'{n}%')
        m=re.search(r'Recorded (\d+:\d+:\d+)',line)
        if m: self.clock.setText(m.group(1))
        m=re.search(r'level (-?[\d.]+) dBFS',line)
        if m: db=float(m.group(1)); self.level.setValue(int(max(0,min(60,db+60)))); self.level_text.setText(f'{db:.1f} dBFS')
        m=re.search(r'LIVE recording directory: (.*?) \| stop',line)
        if m: self.session=Path(m.group(1))
    def process_error(self,err):
        if err==QProcess.ProcessError.FailedToStart and self.mode:
            self.handle_line('ERROR: '+self.proc.errorString()); self.finished(1,QProcess.ExitStatus.CrashExit)
    def finished(self,code,exit_status):
        if not self.mode: return
        self.read_output()
        if self.decoder: self.buffer+=self.decoder.decode(b'',final=True)
        if self.buffer: self.handle_line(self.buffer); self.buffer=''
        mode,path=self.mode,self.current; self.mode=None; self.decoder=None; self.current=None
        if self.stop_file: 
            try: self.stop_file.unlink(missing_ok=True)
            except OSError as e: self.handle_line('WARNING: '+str(e))
            self.stop_file=None
        ok=code==0 and exit_status==QProcess.ExitStatus.NormalExit; self.handle_line(f'Exit code: {code}'); self.progress.setValue(100 if ok else 0); self.progress_label.setText('100%' if ok else '—'); self.status.setText(self.t('Завершено','Finished') if ok else self.t('Помилка · див. журнал','Error · see log')); self.level.setValue(0)
        if mode=='batch':
            self.mark(path,self.t('Готово','Done') if ok else self.t('Помилка','Failed'))
            if self.batch and self.pending: QTimer.singleShot(0,self.next_batch); return
            self.batch=False
        self.set_busy(False)
        if not ok and not self.log_open: self.toggle_log()
        if self.stack.currentIndex()==4: self.refresh_results()
    def toggle_log(self): self.log_open=not self.log_open; self.log_body.setVisible(self.log_open); self.log_toggle.setText(self.t('Журнал','Activity log')+('  ▴' if self.log_open else '  ▾'))
    def matches_filter(self,line):
        severity=self.filter.value()
        if severity=='All': return True
        match=re.search(r'^(?:\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} )?(INFO|WARNING|ERROR|CRITICAL|DEBUG):',line)
        return bool(match and (match.group(1)==severity or severity=='ERROR' and match.group(1)=='CRITICAL'))
    def render_log(self,*_): self.log.setPlainText('\n'.join(x for x in self.log_lines if self.matches_filter(x))); self.log.moveCursor(QTextCursor.MoveOperation.End)
    def clear_log(self): self.log_lines.clear(); self.log.clear()
    def export_log(self):
        p,_=QFileDialog.getSaveFileName(self,self.t('Експорт журналу','Export log'),'stt-log.txt','Text (*.txt)')
        if p:
            try: Path(p).write_text('\n'.join(self.log_lines),encoding='utf-8')
            except OSError as e: self.error(e)
    def output_path(self): return (ROOT/Path(self.fields['output'].text())).resolve()
    def choose_output(self):
        p=QFileDialog.getExistingDirectory(self,self.t('Папка результатів','Output folder'),str(self.output_path()));
        if p: self.fields['output'].setText(p)
    def open_path(self,p):
        if not p.exists(): self.error(self.t('Шлях не існує','Path does not exist')+': '+str(p)); return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(p))): self.error(self.t('Не вдалося відкрити','Could not open')+': '+str(p))
    def open_output(self):
        try: p=self.output_path(); p.mkdir(parents=True,exist_ok=True); self.open_path(p)
        except OSError as e: self.error(e)
    def open_session(self):
        if self.session: self.open_path(self.session)
        else: self.status.setText(self.t('Немає активного запису','No session yet'))
    def refresh_results(self):
        self.results.setRowCount(0); root=self.output_path()
        if not root.is_dir(): return
        try:
            for p in sorted(root.rglob('transcript.html')):
                rel=p.relative_to(root)
                if '.cache' in rel.parts: continue
                i=self.results.rowCount(); self.results.insertRow(i); item=QTableWidgetItem(str(rel.parent)); item.setData(Qt.ItemDataRole.UserRole,str(p)); item.setToolTip(str(p)); self.results.setItem(i,0,item); self.results.setItem(i,1,QTableWidgetItem('HTML'))
        except OSError as e: self.error(e)
    def open_result(self):
        i=self.results.currentRow()
        if i>=0: self.open_path(Path(self.results.item(i,0).data(Qt.ItemDataRole.UserRole)))
    def refresh_vocab(self):
        try: self.vocab.setPlainText(as_lines(load(ROOT/'vocabulary.json'))); self.vocab.document().setModified(False); self.vocab_status.setText(self.t('Завантажено','Loaded'))
        except (OSError,ValueError) as e: self.error(e)
    def apply_vocab(self):
        if self.vocab.document().isModified() and not self.save_vocab(): return
        self.start('apply')
    def reload_vocab(self):
        if not self.vocab.document().isModified() or QMessageBox.question(self,'Sovereign Transcription Toolkit',self.t('Відкинути незбережені зміни?','Discard unsaved changes?'))==QMessageBox.StandardButton.Yes: self.refresh_vocab()
    def save_vocab(self):
        try: atomic(ROOT/'vocabulary.json',parse_lines(self.vocab.toPlainText())); self.vocab.document().setModified(False); self.vocab_status.setText(self.t('Збережено','Saved')); return True
        except (OSError,ValueError) as e: self.error(e); return False
    def refresh_resources(self):
        try: free=shutil.disk_usage(ROOT).free/2**30; self.disk_metric.setText(f'{free:.0f} GiB'); self.resources.setText(f'SSD {free:.1f} GiB  ·  GPU {self.gpu_metric.text()}')
        except OSError: pass
        exe=shutil.which('nvidia-smi')
        if exe and self.gpu.state()==QProcess.ProcessState.NotRunning: self.gpu.start(exe,['--query-gpu=memory.used,memory.total,utilization.gpu','--format=csv,noheader,nounits']); QTimer.singleShot(4500,self.gpu_timeout)
    def gpu_timeout(self):
        if self.gpu.state()!=QProcess.ProcessState.NotRunning: self.gpu.kill()
    def gpu_finished(self,code,_):
        try:
            if code!=0: return
            used,total,util=[int(x.strip()) for x in bytes(self.gpu.readAllStandardOutput()).decode().splitlines()[0].split(',')]; self.gpu_metric.setText(f'{util}% · {used/1024:.1f}/{total/1024:.1f} GiB'); self.resources.setText(f'SSD {self.disk_metric.text()}  ·  GPU {self.gpu_metric.text()}')
        except (ValueError,IndexError): pass
    def closeEvent(self,event):
        if self.mode or self.batch: QMessageBox.information(self,'Sovereign Transcription Toolkit',self.t('Спочатку заверши активний процес.','Finish the active process first.')); event.ignore(); return
        if self.vocab.document().isModified():
            answer=QMessageBox.question(self,'Sovereign Transcription Toolkit',self.t('Зберегти зміни словника?','Save vocabulary changes?'),QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No|QMessageBox.StandardButton.Cancel)
            if answer==QMessageBox.StandardButton.Cancel or (answer==QMessageBox.StandardButton.Yes and not self.save_vocab()): event.ignore(); return
        if not self.save_settings(): event.ignore(); return
        if self.gpu.state()!=QProcess.ProcessState.NotRunning: self.gpu.kill(); self.gpu.waitForFinished(1000)
        event.accept()


def launch():
    app=QApplication.instance() or QApplication(sys.argv[:1]); app.setStyle('Fusion'); app.setFont(QFont('Segoe UI',10)); translator=QTranslator(app); locale=load_config(CONFIG)['locale'];
    if locale=='uk' and translator.load('qtbase_uk',QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)): app.installTranslator(translator)
    window=Window(); window.show(); return app.exec()


if __name__=='__main__':
    sys.exit(launch())
