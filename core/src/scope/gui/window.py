"""Qt window of the SCOPE GUI: a left bar of six steps (Environment, Systems, Pipeline, Run, Cluster, Results) plus a manual.

Requires PySide6. Heavy work is never done in the window thread. `scope run` is started detached (its own session, no pipe to the
window, output in a log file), so closing or crashing the window does not stop it; the window follows the log and finds a run again when reopened.
"""
import os
import sys
import time
from fnmatch import fnmatchcase
from PySide6.QtCore    import Qt, QCoreApplication, QEvent, QObject, QSignalBlocker, QThreadPool, QTimer, Signal
from PySide6.QtGui     import QBrush, QColor, QFont, QFontMetrics, QGuiApplication, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtCore    import QPointF
from PySide6.QtWidgets import (QApplication, QBoxLayout, QButtonGroup, QCheckBox, QDialog, QFrame, QInputDialog, QMenu, QScrollArea, QSizePolicy, QStackedWidget, QComboBox, QFileDialog, QFormLayout, QGraphicsScene, QGraphicsView, QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMessageBox,
                               QPlainTextEdit, QPushButton, QSplitter, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget, QHeaderView, QAbstractItemView)
from scope.gui import backend, theme, updates, workspaces
from scope.gui.tasks import Task

#################
### Session   ###
#################
class Session(QObject):
    """State shared by the tabs: current environment, input reports. Signals tell the tabs to refresh."""
    envChanged      = Signal()
    systemsChanged  = Signal()
    inputsChanged   = Signal()
    message         = Signal(str)
    progressChanged = Signal()

    def __init__(self):
        super().__init__()
        self.env      = None
        self.info     = None
        self.reports  = []
        self.progress = {"ran": False, "cluster": False}
        self._systems = None
        self.envChanged.connect(self.forget_systems); self.systemsChanged.connect(self.forget_systems)      ## connected first, so it runs before the tabs refresh

    def mark(self, key: str, value: bool=True) -> None:
        """Records that a step was completed (a run finished, a cluster test passed) so the left bar can show it."""
        if self.progress.get(key) != value: self.progress[key] = value; self.progressChanged.emit()

    def clear(self) -> None:
        """Forgets the environment, the inputs and the step dots (an empty workspace, or before another workspace is loaded)."""
        self.env, self.info, self.reports, self.progress = None, None, [], {"ran": False, "cluster": False}
        self.envChanged.emit(); self.systemsChanged.emit(); self.inputsChanged.emit(); self.progressChanged.emit()

    def set_environment(self, env: object, info: object) -> None:
        self.env, self.info = env, info
        backend.save_gui_config({"last_env": info.filepath})
        self.envChanged.emit(); self.systemsChanged.emit()

    def add_inputs(self, paths: list) -> None:
        known = {r.path for r in self.reports}
        for p in paths:
            p = os.path.abspath(p)
            if p in known: self.reports = [r for r in self.reports if r.path != p]
            self.reports.append(backend.read_input(p))
        self.inputsChanged.emit()

    def remove_input(self, path: str) -> None:
        self.remove_inputs([path])

    def remove_inputs(self, paths: list) -> None:
        drop = set(paths); self.reports = [r for r in self.reports if r.path not in drop]
        self.inputsChanged.emit()

    def reorder_inputs(self, ordered_paths: list) -> None:
        """Reloads a moved chain in execution order, keeping the positions of other inputs."""
        paths = set(ordered_paths); moved = iter(backend.read_input(path) for path in ordered_paths)
        self.reports = [next(moved) if r.path in paths else r for r in self.reports]
        self.inputsChanged.emit()

    def systems(self) -> list:
        """The systems of the current environment (backend.list_systems), scanned once after each change instead of once per tab."""
        if self._systems is None: self._systems = backend.list_systems(self.info) if self.info else []
        return self._systems

    def forget_systems(self) -> None:
        self._systems = None

set_kind = theme.set_kind

def folder_row(edit: QLineEdit, parent: QWidget) -> QWidget:
    """A line edit with a Browse button that opens a folder picker."""
    box = QWidget(); lay = QHBoxLayout(box); lay.setContentsMargins(0, 0, 0, 0)
    button = QPushButton("Browse…")
    def pick():
        start = edit.text() or os.path.expanduser("~")
        folder = QFileDialog.getExistingDirectory(parent, "Select folder", start)
        if folder: edit.setText(folder)
    button.clicked.connect(pick)
    lay.addWidget(edit, 1); lay.addWidget(button)
    return box

#######################
### Environment tab ###
#######################
class EnvironmentTab(QWidget):
    def __init__(self, session: Session):
        super().__init__()
        self.session = session
        self.name    = QLineEdit("demo")
        self.root    = QLineEdit(); self.root.setPlaceholderText("Project folder: Sources, Systems and Computations are created inside")
        self.sources = QLineEdit(); self.systems = QLineEdit(); self.comps = QLineEdit(); self.savedir = QLineEdit()
        self.root.textChanged.connect(self.fill_from_root)            ## textChanged, not editingFinished: the Browse button sets the text without finishing an edit
        form = QFormLayout()
        form.addRow("Name", self.name)
        form.addRow("Project folder", folder_row(self.root, self))
        form.addRow("Sources", folder_row(self.sources, self)); form.addRow("Systems", folder_row(self.systems, self)); form.addRow("Computations", folder_row(self.comps, self))
        form.addRow("Save environment file in", folder_row(self.savedir, self))
        create = QPushButton("Create local environment"); create.setProperty("primary", True); create.clicked.connect(self.create)
        opens  = QPushButton("Open existing environment…"); opens.clicked.connect(self.open_existing)
        row = QHBoxLayout(); row.addWidget(create); row.addWidget(opens); row.addStretch(1)
        self.summary = QPlainTextEdit(); self.summary.setReadOnly(True)
        note = QLabel("Cluster settings (scheduler, queues, modules) are created on the cluster with `scope config`. This tab only creates local environments.")
        note.setWordWrap(True)
        lay = QVBoxLayout(self); lay.addLayout(form); lay.addLayout(row); lay.addWidget(note); lay.addWidget(self.summary, 1)
        session.envChanged.connect(self.show_summary)

    def fill_from_root(self) -> None:
        root = self.root.text().strip()
        if not root: return
        for edit, sub in ((self.sources, "Sources"), (self.systems, "Systems"), (self.comps, "Computations")): edit.setText(os.path.join(root, sub))
        self.savedir.setText(root)

    def create(self) -> None:
        if self.root.text().strip() and not (self.sources.text().strip() and self.systems.text().strip() and self.comps.text().strip() and self.savedir.text().strip()): self.fill_from_root()
        try:
            env, info = backend.create_environment(self.name.text(), self.sources.text(), self.systems.text(), self.comps.text(), self.savedir.text())
        except Exception as exc:
            QMessageBox.warning(self, "Cannot create environment", str(exc)); return
        self.session.set_environment(env, info)

    def open_existing(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Open environment (a pickle file: open only files you trust)", self.savedir.text() or os.path.expanduser("~"), "SCOPE environment (*.npy)")
        if path: self.load(path)

    def load(self, path: str) -> bool:
        try: env, info = backend.load_environment(path)
        except Exception as exc:
            QMessageBox.warning(self, "Cannot open environment", f"{type(exc).__name__}: {exc}"); return False
        self.session.set_environment(env, info); return True

    def show_summary(self) -> None:
        i = self.session.info
        if i is None:                                                                 ## an empty workspace: nothing to show, and no folders of another project left in the form
            self.root.blockSignals(True); [e.setText("") for e in (self.root, self.sources, self.systems, self.comps, self.savedir)]; self.root.blockSignals(False)
            self.summary.setPlainText("No environment in this workspace yet. Choose a project folder and press Create local environment, or open an existing environment."); return
        self.name.setText(i.name); self.root.blockSignals(True)                      ## show the loaded environment in the form (the root box is only a helper)
        self.sources.setText(i.sources_path); self.systems.setText(i.systems_path); self.comps.setText(i.computations_path); self.savedir.setText(os.path.dirname(i.filepath))
        common = os.path.commonpath([i.sources_path, i.systems_path, i.computations_path]) if i.sources_path and i.systems_path and i.computations_path else ""
        self.root.setText(common if common and os.path.dirname(i.sources_path.rstrip("/")) == common else ""); self.root.blockSignals(False)
        lines = [f"Environment:   {i.name}", f"File:          {i.filepath}", f"Scheduler:     {i.scheduler}", f"Sources:       {i.sources_path}", f"Systems:       {i.systems_path}", f"Computations:  {i.computations_path}"]
        if i.missing: lines.append(f"\nWARNING: folder(s) not found on this machine: {', '.join(i.missing)}. The environment was probably created on another computer.")
        if i.scheduler == "local": lines.append("\nLocal environment: SCOPE builds workflows and registers existing outputs, but does not write inputs or submit jobs.")
        if i.queues: lines.append("Queues:        " + ", ".join(i.queues))
        if any(i.modules.values()): lines.append(f"Modules:       {i.modules}")
        self.summary.setPlainText("\n".join(lines))

###################
### Systems tab ###
###################
from scope.gui.systems_view import SystemsTab        # noqa: E402  (System -> Source -> State tree, charge and spin)

####################
### Pipeline tab ###
####################
class GraphView(QGraphicsView):
    editRequested = Signal(str)                                                  ## node id: open its input file in the form
    linkRequested = Signal(str, str)                                             ## (A, B): a drag from job A onto job B, "B waits for A"

    """Draws the pipeline left to right as SCOPE's manuscript does: jobs (boxes) and the States they read and write (pills).

    State -> job: the job starts from that geometry (istate). Job -> state: the job writes it (fstate). A dashed arrow back from a job to
    the state it read means the job adds its results to that state (a freq job on the optimised geometry). Dotted grey arrows are
    requisites (B waits for A, timing only); dashed red arrows mean A blocks B (constrains). A pill with a dashed border is a state no
    loaded job writes ('initial', or one that must already exist). A box with a dashed orange border is a job no loaded file defines.
    A red badge marks a job that lists itself as a requisite (it would never start).
    """
    def __init__(self):
        self._scene = QGraphicsScene()                    ## kept in an attribute: PySide6 deletes a scene that only the view references
        super().__init__(self._scene); self.jobs, self.boxes, self.drag_from, self.drag_line = set(), {}, None, None
        self.job_items = {}
        self.setRenderHint(QPainter.Antialiasing)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff); self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setMinimumHeight(148)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event); self.fit()

    def node_at(self, pos) -> str:
        """The job (node id) under a point of the view, or ''."""
        for item in self.items(pos):
            if item.data(0): return str(item.data(0))
        return ""

    def contextMenuEvent(self, event) -> None:
        node = self.node_at(event.pos())
        if not node or node not in self.jobs: return
        menu = QMenu(self)
        menu.addAction("Edit its input file…", lambda: self.editRequested.emit(node))
        menu.exec(event.globalPos())

    ##### drag from job A onto job B: "B waits for A" (the page shows what changes and asks before writing) #####
    def mousePressEvent(self, event) -> None:
        node = self.node_at(event.position().toPoint())
        if event.button() == Qt.LeftButton and node in self.jobs: self.drag_from = node; event.accept(); return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if not self.drag_from: super().mouseMoveEvent(event); return
        start, end = self.boxes[self.drag_from].center(), self.mapToScene(event.position().toPoint())
        if self.drag_line is None: self.drag_line = self._scene.addLine(start.x(), start.y(), end.x(), end.y(), QPen(QColor(theme.colors()["accent"]), 2.4, Qt.DashLine))
        else: self.drag_line.setLine(start.x(), start.y(), end.x(), end.y())
        target = self.node_at(event.position().toPoint()); self.viewport().setCursor(Qt.DragLinkCursor if target in self.jobs and target != self.drag_from else Qt.ClosedHandCursor)

    def mouseReleaseEvent(self, event) -> None:
        if not self.drag_from: super().mouseReleaseEvent(event); return
        a, self.drag_from = self.drag_from, None; self.viewport().unsetCursor()
        if self.drag_line is not None: self._scene.removeItem(self.drag_line); self.drag_line = None
        b = self.node_at(event.position().toPoint())
        if b in self.jobs and b != a: self.linkRequested.emit(a, b)

    def mouseDoubleClickEvent(self, event) -> None:
        node = self.node_at(event.position().toPoint())
        if node in self.jobs: self.editRequested.emit(node)
        else: super().mouseDoubleClickEvent(event)

    def fit(self) -> None:
        rect = self._scene.itemsBoundingRect()
        if rect.isEmpty(): return
        self.fitInView(self._scene.sceneRect(), Qt.KeepAspectRatio)
        if self.transform().m11() > 1: self.resetTransform(); self.centerOn(rect.center())

    def highlight(self, checked: set) -> None:
        colors = theme.colors()
        for node, box in self.job_items.items():
            box.setPen(QPen(QColor(colors["accent" if node in checked else "edge"]), 2.4 if node in checked else 1.5))

    def draw(self, reports: list, sources: "list | None"=None, focus: "set | None"=None) -> None:
        scene = self._scene; scene.clear()
        nodes, edges, _ = backend.state_graph(reports, sources)
        if focus is not None:
            visible = focus | {b if a in focus else a for a, b, _ in edges if a in focus or b in focus}
            visible |= {a for a, b, kind in edges if kind == "writes" and b in visible}
            nodes = {n: value for n, value in nodes.items() if n in visible}
            edges = [(a, b, kind) for a, b, kind in edges if a in visible and b in visible]
        by_node = {r.node: r for r in reports if r.ok and r.node in nodes}
        self.jobs = set(by_node)
        self.boxes, self.job_items, self.drag_from, self.drag_line = {}, {}, None, None
        place  = backend.layout_graph(nodes, edges)
        c      = theme.colors()
        self.setBackgroundBrush(QBrush(QColor(c["base"])))
        ink, arrow, red, sub_ink = QColor(c["text"]), QColor(c["edge"]), QColor(c["constrain"]), QColor(c["sub"])
        state_font = QFont(self.font()); job_font = QFont(state_font); job_font.setBold(True)
        fonts = {"state": state_font, "given": QFont(state_font), "job": job_font, "missing": job_font}
        fonts["given"].setItalic(True)
        widths = {n: max(66, QFontMetrics(fonts[kind]).horizontalAdvance(label) + 22) for n, (kind, label) in nodes.items()}
        columns = {}
        for n, (col, _) in place.items(): columns[col] = max(columns.get(col, 0), widths[n])
        positions, x = {}, 0
        for col in sorted(columns):
            positions[col] = x; x += columns[col] + 30
        rect = {}
        for n, (col, row) in place.items():
            w, h = widths[n], 32 if nodes[n][0] in ("state", "given") else 38
            rect[n] = (positions[col] + (columns[col] - w) / 2, row * 74 + (38 - h) / 2, w, h)
        def arrowhead(p1, p2, colour):
            d = p2 - p1; n = (d.x() ** 2 + d.y() ** 2) ** 0.5 or 1; ux, uy = d.x() / n, d.y() / n
            l = QPointF(-ux * 12 - uy * 5, -uy * 12 + ux * 5); r = QPointF(-ux * 12 + uy * 5, -uy * 12 - ux * 5)
            scene.addPolygon(QPolygonF([p2, p2 + l, p2 + r]), QPen(colour), QBrush(colour))
        for a, b, kind in edges:
            (ax, ay, aw, ah), (bx, by, bw, bh) = rect[a], rect[b]
            if kind == "updates":                                                ## back to the state it read, under both boxes
                p1, p2 = QPointF(ax + aw / 2, ay + ah), QPointF(bx + bw / 2, by + bh)
                low = max(ay + ah, by + bh) + 18; pen = QPen(arrow, 1.8, Qt.DashLine)
                for s, e in ((p1, QPointF(p1.x(), low)), (QPointF(p1.x(), low), QPointF(p2.x(), low)), (QPointF(p2.x(), low), p2)): scene.addLine(s.x(), s.y(), e.x(), e.y(), pen)
                arrowhead(QPointF(p2.x(), low), p2, arrow); continue
            p1, p2 = QPointF(ax + aw, ay + ah / 2), QPointF(bx, by + bh / 2)
            colour = red if kind == "constrain" else (sub_ink if kind == "requisite" else arrow)
            style  = {"constrain": Qt.DashLine, "requisite": Qt.DotLine}.get(kind, Qt.SolidLine)
            pen = QPen(colour, 1.6 if kind == "requisite" else 2.4, style)
            if kind == "requisite" and ay == by:
                start, end = QPointF(ax + aw / 2, ay), QPointF(bx + bw / 2, by)
                corner = QPointF(end.x(), by - 15)
                path = QPainterPath(start); path.lineTo(start.x(), ay - 15); path.lineTo(corner); path.lineTo(end)
                scene.addPath(path, pen); arrowhead(corner, end, colour)
            else:
                scene.addLine(p1.x(), p1.y(), p2.x(), p2.y(), pen); arrowhead(p1, p2, colour)
        selfish = {r.node for r in reports if r.ok and r.job in r.requisites}
        for n, (kind, label) in nodes.items():
            x, y, w, h = rect[n]
            if kind in ("state", "given"):
                pen = QPen(QColor(c["accent"]), 1.8, Qt.DashLine if kind == "given" else Qt.SolidLine)
                pill = QPainterPath(); pill.addRoundedRect(x, y, w, h, h / 2, h / 2); scene.addPath(pill, pen, QBrush(QColor(c["base"])))
                t = scene.addText(label, fonts[kind]); t.setDefaultTextColor(ink)
                t.setPos(x + (w - t.boundingRect().width()) / 2, y + (h - t.boundingRect().height()) / 2)
                t.setToolTip(f"State '{label}'" + (": written by none of the loaded jobs (it must already exist in the system)" if kind == "given" else ""))
                continue
            fill = QColor(c["node"]) if kind == "job" else QColor(c["node_missing"])
            pen  = QPen(QColor(c["warn"]), 2, Qt.DashLine) if kind == "missing" else QPen(QColor(c["edge"]), 1.5)
            box = scene.addRect(x, y, w, h, pen, QBrush(fill)); box.setData(0, n); self.boxes[n] = box.rect()
            report = by_node.get(n)
            title  = scene.addText(label, job_font); title.setDefaultTextColor(QColor(c["node_text"]))
            title.setPos(x + (w - title.boundingRect().width()) / 2, y + (h - title.boundingRect().height()) / 2); title.setData(0, n)
            tip = f"{n}\nReads '{report.istate}' and writes '{report.fstate}'.\nDouble-click to edit. Drag onto another job to preview a link." if report else f"{n}\nNo loaded input defines this job."
            box.setToolTip(tip); title.setToolTip(tip)
            if report: self.job_items[n] = box
            if n in selfish:
                badge = scene.addText("requires itself: never starts"); badge.setDefaultTextColor(red); bf = badge.font(); bf.setBold(True); badge.setFont(bf); badge.setPos(x, y + h + 2)
        if not nodes: scene.addText("No valid inputs yet. Use New input… or Import input….").setDefaultTextColor(ink)
        scene.setSceneRect(scene.itemsBoundingRect().adjusted(-14, -14, 14, 14)); self.fit()

class PipelineInputTable(QTableWidget):
    """Uses the input checkboxes for single and range selection."""
    checksChanged = Signal()

    def __init__(self, columns: list):
        super().__init__(0, len(columns))
        self.setHorizontalHeaderLabels(columns)
        self.setSelectionMode(QAbstractItemView.NoSelection); self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setAlternatingRowColors(True); self.verticalHeader().hide()
        header = self.horizontalHeader(); header.setDefaultAlignment(Qt.AlignCenter); header.setSectionResizeMode(QHeaderView.Stretch)
        header.setSectionResizeMode(0, QHeaderView.Fixed); header.resizeSection(0, 34)
        for col in (5, 6, 7, 8): header.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        self.anchor, self.skip_release = "", False

    def checked_paths(self) -> set:
        return {self.item(i, 0).data(Qt.UserRole) for i in range(self.rowCount()) if self.item(i, 0).checkState() == Qt.Checked}

    def mousePressEvent(self, event) -> None:
        self.skip_release = False
        index = self.indexAt(event.position().toPoint())
        if event.button() != Qt.LeftButton or not index.isValid():
            super().mousePressEvent(event); return
        row = index.row(); item = self.item(row, 0)
        shift = bool(event.modifiers() & Qt.ShiftModifier)
        toggle = bool(event.modifiers() & (Qt.ControlModifier | Qt.MetaModifier))
        if not shift:
            self.anchor = item.data(Qt.UserRole)
        if not (shift or toggle):
            super().mousePressEvent(event); return
        with QSignalBlocker(self):
            self.setCurrentCell(row, 0)
            if shift:
                anchor = next((i for i in range(self.rowCount()) if self.item(i, 0).data(Qt.UserRole) == self.anchor), row)
                self.anchor = self.item(anchor, 0).data(Qt.UserRole)
                first, last = sorted((anchor, row))
                for i in range(self.rowCount()):
                    if first <= i <= last: self.item(i, 0).setCheckState(Qt.Checked)
                    elif not toggle: self.item(i, 0).setCheckState(Qt.Unchecked)
            else:
                item.setCheckState(Qt.Unchecked if item.checkState() == Qt.Checked else Qt.Checked)
        self.skip_release = True; event.accept(); self.checksChanged.emit()

    def mouseReleaseEvent(self, event) -> None:
        if self.skip_release:
            self.skip_release = False; event.accept(); return
        super().mouseReleaseEvent(event)

class PipelineTab(QWidget):
    COLUMNS = ["", "File", "Branch", "Sources", "Job", "Software", "Type", "Processors", "Status"]

    def __init__(self, session: Session):
        super().__init__()
        self.session = session
        self.table = PipelineInputTable(self.COLUMNS); self.table_reports = []
        self.table.itemChanged.connect(lambda _: self.update_actions()); self.table.checksChanged.connect(self.update_actions)
        self.table.cellClicked.connect(self.show_input_scope); self.table.cellDoubleClicked.connect(lambda row, col: self.edit_path(self.table_reports[row].path) if col else None)
        self.graph   = GraphView()
        new    = QPushButton("New input…"); new.setProperty("primary", True); new.clicked.connect(self.new_input)
        add    = QPushButton("Import input…"); add.clicked.connect(self.add)
        add.setToolTip("Select one or more SCOPE input files to add to this pipeline.")
        self.edit_btn = QPushButton("Edit input…"); self.edit_btn.clicked.connect(self.edit_selected)
        self.chain_btn = QPushButton("Chain selected…"); self.chain_btn.clicked.connect(self.chain_selected)
        self.up_btn, self.down_btn, self.remove_btn = QPushButton("↑ Move up"), QPushButton("↓ Move down"), QPushButton("Remove")
        self.up_btn.clicked.connect(lambda: self.move(-1)); self.down_btn.clicked.connect(lambda: self.move(1)); self.remove_btn.clicked.connect(self.remove)
        self.remove_btn.setToolTip("Remove the checked inputs from this pipeline and keep their files on disk.")
        review = QPushButton("Review…"); review.clicked.connect(self.review)
        review.setToolTip("Every input file as it will run with this workspace's environment: job, type, states, what it waits for, processors, queue, whether it submits, and what needs a look.")
        self.chain_btn.setToolTip("Check two or more jobs to link them in order. Preview the changes before saving.")
        self.graph.linkRequested.connect(lambda a, b: self.link(self.report_of(a), self.report_of(b)))
        self.graph.editRequested.connect(lambda node: self.edit_path(self.report_of(node).path))

        self.create_group, self.move_group = QWidget(), QWidget()
        create = QHBoxLayout(self.create_group); create.setContentsMargins(0, 0, 0, 0); create.addWidget(new); create.addWidget(add)
        actions = QHBoxLayout(self.move_group); actions.setContentsMargins(0, 0, 0, 0)
        for button in (self.up_btn, self.down_btn, self.remove_btn): actions.addWidget(button)
        toolbar = QWidget(); toolbar.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.toolbar_layout = QBoxLayout(QBoxLayout.LeftToRight, toolbar); self.toolbar_layout.setContentsMargins(0, 0, 0, 0); self.toolbar_layout.setSpacing(8)
        self.toolbar_layout.addWidget(self.create_group, 1, Qt.AlignLeft); self.toolbar_layout.addWidget(self.move_group, 0, Qt.AlignRight)
        self.selection = QLabel()
        hint = QLabel("Shift-click to select a range"); hint.setObjectName("pagesub")
        self.selection_group, self.review_group = QWidget(), QWidget()
        selection = QHBoxLayout(self.selection_group); selection.setContentsMargins(0, 0, 0, 0); selection.addWidget(self.selection); selection.addWidget(hint)
        review_actions = QHBoxLayout(self.review_group); review_actions.setContentsMargins(0, 0, 0, 0)
        for button in (self.edit_btn, self.chain_btn, review): review_actions.addWidget(button)
        footer = QWidget(); footer.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.footer_layout = QBoxLayout(QBoxLayout.LeftToRight, footer); self.footer_layout.setContentsMargins(0, 0, 0, 0)
        self.footer_layout.addWidget(self.selection_group, 1, Qt.AlignLeft); self.footer_layout.addWidget(self.review_group, 0, Qt.AlignRight)
        input_box = QWidget(); inputs = QVBoxLayout(input_box); inputs.setContentsMargins(0, 0, 0, 0)
        title = QLabel("Inputs"); title.setObjectName("detailtitle")
        inputs.addWidget(title); inputs.addWidget(toolbar); inputs.addWidget(self.table, 1); inputs.addWidget(footer)

        self.against = QComboBox(); self.against.setToolTip("The sources of this system decide exactly which jobs share a source (workflow selectors such as 'hs*' are matched against them). Without a system, selectors are compared by name only.")
        self.against.currentIndexChanged.connect(self.refresh)
        self.against.setMinimumContentsLength(12); self.against.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.against.setAccessibleName("Check against system")
        self.branch, self.workflow = QComboBox(), QComboBox()
        self.branch.setAccessibleName("Branch"); self.workflow.setAccessibleName("Workflow / Sources")
        for combo in (self.branch, self.workflow): combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon); combo.setMinimumContentsLength(10)
        self.branch.currentIndexChanged.connect(self.fill_workflows); self.workflow.currentIndexChanged.connect(self.draw_scheme)
        title = QLabel("Pipeline scheme"); title.setObjectName("detailtitle")
        self.scheme_info = theme.info_button(self, "How to read the pipeline scheme",
            "Read left to right. Boxes are jobs. Pills are states. A dashed pill is a state no loaded input writes.\n"
            "A dotted grey arrow points to a job that waits for the previous job. A dashed red arrow points to a job it blocks.\n"
            "A dashed return arrow points to the same state when a job writes back to the state it read. A dashed orange box marks a referenced job whose input is missing.\n"
            "Drag from one job onto another to preview a link between them.")
        heading = QHBoxLayout(); heading.setSpacing(3); heading.addWidget(title); heading.addWidget(self.scheme_info); heading.addStretch(1)
        heading.addWidget(QLabel("Check against system")); heading.addWidget(self.against)
        context = QHBoxLayout(); context.addWidget(QLabel("Branch")); context.addWidget(self.branch); context.addSpacing(10)
        context.addWidget(QLabel("Workflow / Sources")); context.addWidget(self.workflow); context.addStretch(1)
        self.issues = QLabel(); self.issues.setWordWrap(True); set_kind(self.issues, "warn")
        graph_box = QWidget(); gl = QVBoxLayout(graph_box); gl.setContentsMargins(0, 0, 0, 0)
        gl.addLayout(heading); gl.addLayout(context); gl.addWidget(self.graph, 1); gl.addWidget(self.issues)
        self.split = QSplitter(Qt.Vertical); self.split.setChildrenCollapsible(False); self.split.addWidget(input_box); self.split.addWidget(graph_box)
        self.split.setStretchFactor(0, 2); self.split.setStretchFactor(1, 1); self.split.setSizes([420, 230])
        lay = QVBoxLayout(self); lay.addWidget(self.split, 1)
        session.inputsChanged.connect(self.refresh); session.systemsChanged.connect(self.fill_systems)
        self.fill_systems()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        width = self.layout().contentsRect().width()
        for layout, left, right in ((self.toolbar_layout, self.create_group, self.move_group), (self.footer_layout, self.selection_group, self.review_group)):
            wide = width >= left.sizeHint().width() + right.sizeHint().width() + layout.spacing()
            layout.setDirection(QBoxLayout.LeftToRight if wide else QBoxLayout.TopToBottom)
            layout.setAlignment(right, Qt.AlignRight if wide else Qt.AlignLeft)

    def fill_systems(self) -> None:
        current = self.against.currentText()
        self.against.blockSignals(True); self.against.clear(); self.against.addItem("Source names only", "")
        for r in self.session.systems():
            if r.file: self.against.addItem(r.name, r.file)
        i = self.against.findText(current); self.against.setCurrentIndex(max(i, 0)); self.against.blockSignals(False)
        self.refresh()

    def sources(self) -> "list | None":
        from scope.gui import systems
        file = self.against.currentData()
        return systems.source_names(file) if file else None

    def display_sources(self, workflow: str, sources: "list | None") -> str:
        selectors = workflow.split(",")
        if "*" in selectors or (sources and all(any(fnmatchcase(name.lower(), selector) for selector in selectors) for name in sources)):
            return "*"
        return workflow

    def fill_workflows(self) -> None:
        current = self.workflow.currentData()
        workflows = list(dict.fromkeys(r.workflow_label for r in self.session.reports if r.ok and r.branch == self.branch.currentData()))
        sources = self.sources()
        with QSignalBlocker(self.workflow):
            self.workflow.clear()
            for workflow in workflows:
                self.workflow.addItem(self.display_sources(workflow, sources), workflow)
                self.workflow.setItemData(self.workflow.count() - 1, workflow, Qt.ToolTipRole)
            if not workflows: self.workflow.addItem("—")
            self.workflow.setCurrentIndex(max(0, self.workflow.findData(current)))
            self.workflow.setEnabled(len(workflows) > 1)
        self.draw_scheme()

    def draw_scheme(self) -> None:
        branch, workflow = self.branch.currentData(), self.workflow.currentData()
        focus = {r.node for r in self.session.reports if r.ok and (r.branch, r.workflow_label) == (branch, workflow)}
        self.graph.draw(self.session.reports, self.sources(), focus)
        self.graph.highlight({r.node for r in self.checked_reports() if r.ok})

    def show_input_scope(self, row: int, _col: int) -> None:
        report = self.table_reports[row]
        if report.ok:
            self.branch.setCurrentIndex(self.branch.findData(report.branch))
            self.workflow.setCurrentIndex(self.workflow.findData(report.workflow_label))

    def start_dir(self) -> str:
        return os.path.dirname(self.session.info.filepath) if self.session.info else os.path.expanduser("~")

    def known_queues(self) -> list:
        """The queues of the local environment and of the cluster's environment (known after Test connection on the Cluster page)."""
        local  = list(self.session.info.queues) if self.session.info else []
        remote = getattr(self.window(), "remote_tab", None)
        return list(dict.fromkeys(local + list(((getattr(remote, "probe", None) or {}).get("env") or {}).get("queues") or [])))

    def new_input(self) -> None:
        from scope.gui.editor import InputEditor
        dialog = InputEditor(self, self.start_dir(), reports=self.session.reports, queues=self.known_queues())
        if dialog.exec() and dialog.saved_path: self.session.add_inputs([dialog.saved_path])

    def report_of(self, node: str) -> "backend.InputReport":
        return next(r for r in self.session.reports if r.ok and r.node == node)

    def link(self, a: "backend.InputReport", b: "backend.InputReport") -> None:
        """B waits for A and starts from A's result: shows exactly what changes in B's file and writes it only if the user agrees."""
        from scope.gui.editor import LinkDialog
        try: change = backend.link_jobs(a, b, self.session.reports, self.sources())
        except ValueError as exc: QMessageBox.information(self, "These jobs cannot be linked", str(exc)); return
        except OSError as exc: QMessageBox.warning(self, "Cannot read file", str(exc)); return
        if LinkDialog(self, a.job, b.job, change).exec() != QDialog.Accepted: return
        try:
            with open(change.path, "w") as fh: fh.write(change.new_text)
        except OSError as exc: QMessageBox.warning(self, "Not saved", str(exc)); return
        self.session.add_inputs([change.path])

    def review(self) -> None:
        from scope.gui.review_view import ReviewDialog
        i = self.session.info
        where = f"With environment '{i.name}' ({i.scheduler}):" if i else "No environment yet: queues and submission are not checked."
        ReviewDialog(self, backend.review_rows(self.session.reports, i.scheduler if i else "", i.queues if i else None, self.sources()), where).exec()

    def chain_selected(self) -> None:
        chosen = self.checked_reports()
        if len(chosen) < 2: QMessageBox.information(self, "Check several jobs", "Check two or more inputs in the table."); return
        if any(not r.ok for r in chosen): QMessageBox.information(self, "Not valid inputs", "Fix the files SCOPE does not accept first."); return
        self.chain(backend.chain_order(chosen, self.sources()))

    def chain(self, ordered: list) -> None:
        """Shows the chain (reorderable) and every change it makes; writes the changed files only if the user saves."""
        from scope.gui.editor import ChainDialog
        dialog = ChainDialog(self, ordered, self.session.reports, self.sources())
        if dialog.exec() != QDialog.Accepted or not dialog.links: return
        written = []
        for change in dialog.links:
            try:
                with open(change.path, "w") as fh: fh.write(change.new_text)
                written.append(change.path)
            except OSError as exc: QMessageBox.warning(self, "Not saved", f"{change.path}: {exc}"); break
        if written: self.session.add_inputs(written)

    def checked_reports(self) -> list:
        paths = self.table.checked_paths()
        return [r for r in self.table_reports if r.path in paths]

    def update_actions(self) -> None:
        chosen = self.checked_reports()
        paths = {r.path for r in chosen}; count = len(paths)
        self.selection.setText(f"{count} selected" if count else "No inputs selected")
        self.edit_btn.setEnabled(count == 1); self.chain_btn.setEnabled(count >= 2); self.remove_btn.setEnabled(bool(count))
        color = QBrush(QColor(theme.colors()["highlight"]))
        with QSignalBlocker(self.table):
            for i, report in enumerate(self.table_reports):
                highlight = color if report.path in paths else QBrush()
                for j in range(len(self.COLUMNS)): self.table.item(i, j).setBackground(highlight)
        self.graph.highlight({r.node for r in chosen if r.ok})
        try:
            order = backend.chain_for_move(self.session.reports, chosen, self.sources()) if chosen else []
            tip = "Move the checked jobs one step within their chain. Review the changes before saving." if order else "Check an input to move it."
        except ValueError as exc:
            order, tip = [], str(exc)
        for direction, button in ((-1, self.up_btn), (1, self.down_btn)):
            button.setEnabled(backend.moved_chain(order, paths, direction) != order); button.setToolTip(tip)

    def move(self, direction: int) -> None:
        from scope.gui.editor import ChainDialog
        paths = self.table.checked_paths()
        snapshot = tuple(self.session.reports)
        reports = [backend.read_input(r.path) for r in snapshot]
        sources = self.sources()
        try:
            chain = backend.chain_for_move(reports, [r for r in reports if r.path in paths], sources)
            order = backend.moved_chain(chain, paths, direction)
            if order == chain: return
            changes = backend.plan_chain_move(chain, order)
        except (OSError, ValueError) as exc: QMessageBox.warning(self, "Cannot move inputs", str(exc)); return
        dialog = ChainDialog(self, order, reports, sources, reorder_changes=changes)
        if dialog.exec() != QDialog.Accepted: return
        if snapshot != tuple(self.session.reports):
            QMessageBox.warning(self, "Inputs changed", "Open the move preview again to use the current inputs."); return
        try: backend.save_chain_move(changes)
        except OSError as exc: QMessageBox.warning(self, "Move could not be saved", str(exc)); return
        self.session.reorder_inputs([r.path for r in order])

    def edit_selected(self) -> None:
        chosen = self.checked_reports()
        if len(chosen) == 1: self.edit_path(chosen[0].path)

    def edit_path(self, path: str) -> None:
        from scope.gui.editor import InputEditor
        try:
            with open(path) as f: form, extras = backend.sections_to_form(backend.parse_sections(f.read()))
        except OSError as exc: QMessageBox.warning(self, "Cannot read file", str(exc)); return
        dialog = InputEditor(self, os.path.dirname(path), form, extras, os.path.basename(path), reports=[r for r in self.session.reports if r.path != path], queues=self.known_queues())
        if dialog.exec() and dialog.saved_path: self.session.add_inputs([dialog.saved_path])

    def add(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Import SCOPE inputs", self.start_dir(), "Scope input (*.scope *.inp *.txt);;All files (*)")
        if paths: self.session.add_inputs(paths)

    def remove(self) -> None:
        paths = [r.path for r in self.checked_reports()]
        if not paths: return
        text = f"Remove {len(paths)} checked input(s) from this pipeline? Their files stay on disk."
        if QMessageBox.question(self, "Remove checked inputs", text) == QMessageBox.Yes: self.session.remove_inputs(paths)

    def refresh(self) -> None:
        reports, sources = self.session.reports, self.sources()
        checked = self.table.checked_paths()
        issues  = backend.pipeline_issues(reports, sources)
        by_file = {}
        for path, message in issues: by_file.setdefault(path, []).append(message)
        cycles = {n for cycle in backend.build_graph(reports, sources)[2] for n in cycle} if "" in by_file else set()
        self.table_reports = backend.chain_order(reports, sources)
        colors = theme.colors()
        with QSignalBlocker(self.table):
            self.table.setRowCount(len(self.table_reports))
            for i, r in enumerate(self.table_reports):
                problems = by_file.get(r.path, []) + (["This job is in a cycle of requisites."] if r.node in cycles else [])
                status = (r.error or "Invalid input") if not r.ok else ("\n".join(problems) or "OK")
                fields = [r.branch, self.display_sources(r.workflow_label, sources), r.job, r.software, r.comp_type, str(r.procs)] if r.ok else [""] * 6
                cells = ["", os.path.basename(r.path), *fields, "●"]
                for j, text in enumerate(cells):
                    item = QTableWidgetItem(text); item.setTextAlignment(Qt.AlignCenter); self.table.setItem(i, j, item)
                check = self.table.item(i, 0); check.setData(Qt.UserRole, r.path)
                check.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable); check.setCheckState(Qt.Checked if r.path in checked else Qt.Unchecked)
                check.setData(Qt.AccessibleTextRole, f"Select {os.path.basename(r.path)}")
                self.table.item(i, 1).setToolTip(r.path)
                status_item = self.table.item(i, len(self.COLUMNS) - 1)
                status_item.setForeground(QBrush(QColor(colors["ok" if r.ok and not problems else "err"])))
                status_item.setToolTip(status); status_item.setData(Qt.AccessibleTextRole, status)
        messages = list(dict.fromkeys(message for _, message in issues))
        self.issues.setText(f"{len(messages)} pipeline issue{'s' if len(messages) != 1 else ''}. Hover here or over a red status for details." if messages else "")
        self.issues.setToolTip("\n".join(messages)); self.issues.setVisible(bool(messages))
        current = self.branch.currentData()
        branches = list(dict.fromkeys(r.branch for r in reports if r.ok))
        with QSignalBlocker(self.branch):
            self.branch.clear()
            for branch in branches: self.branch.addItem(branch, branch)
            if not branches: self.branch.addItem("—")
            self.branch.setCurrentIndex(max(0, self.branch.findData(current)))
            self.branch.setEnabled(len(branches) > 1)
        self.fill_workflows()
        self.update_actions()

###############
### Run tab ###
###############
class RunTab(QWidget):
    def __init__(self, session: Session):
        super().__init__()
        self.session = session
        self.record, self.offset, self.accept_legacy = None, 0, False       ## accept_legacy: show runs recorded before workspaces existed (the Default workspace)
        self.timer   = QTimer(self); self.timer.timeout.connect(self.tick)
        self.system  = QComboBox(); self.system.currentTextChanged.connect(lambda _: self.update_warning())
        self.quiet, self.verbose, self.errors = QCheckBox("quiet (-q)"), QCheckBox("verbose (-v)"), QCheckBox("handle errors (-e)")
        self.warning = QLabel(); self.warning.setWordWrap(True); set_kind(self.warning, "err")
        self.run_btn  = QPushButton("Run"); self.run_btn.setProperty("primary", True); self.run_btn.clicked.connect(self.start)
        self.stop_btn = QPushButton("Stop"); self.stop_btn.clicked.connect(self.stop); self.stop_btn.setEnabled(False)
        self.log      = QPlainTextEdit(); self.log.setReadOnly(True); self.log.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.status   = QLabel("Idle")
        self.system.setMinimumContentsLength(12); self.system.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        top = QHBoxLayout(); top.addWidget(QLabel("System")); top.addWidget(self.system, 1); top.addWidget(self.run_btn); top.addWidget(self.stop_btn)
        flags = QHBoxLayout(); [flags.addWidget(w) for w in (self.quiet, self.verbose, self.errors)]; flags.addStretch(1)
        from scope.gui.review_view import ReviewTable
        self.review = ReviewTable(); self.review_note = QLabel(); self.review_note.setWordWrap(True)
        review_box = QWidget(); rb = QVBoxLayout(review_box); rb.setContentsMargins(0, 0, 0, 0); rb.addWidget(QLabel("Review: every input file as it will run here")); rb.addWidget(self.review, 1); rb.addWidget(self.review_note)
        split = QSplitter(Qt.Vertical); split.addWidget(review_box); split.addWidget(self.log); split.setStretchFactor(0, 1); split.setStretchFactor(1, 2)
        lay = QVBoxLayout(self); lay.addLayout(top); lay.addLayout(flags); lay.addWidget(self.warning); lay.addWidget(split, 1); lay.addWidget(self.status)
        session.systemsChanged.connect(self.refresh); session.inputsChanged.connect(self.refresh); session.envChanged.connect(self.refresh)

    def refresh(self) -> None:
        current = self.system.currentText()
        self.system.clear()
        self.system.addItems([r.name for r in self.session.systems() if r.file])
        if current: self.system.setCurrentText(current)
        self.update_warning()

    def update_warning(self) -> None:
        from scope.gui import systems
        i = self.session.info; row = next((r for r in self.session.systems() if r.name == self.system.currentText() and r.file), None)
        self.review.show_rows(backend.review_rows(self.session.reports, i.scheduler if i else "", i.queues if i else None, systems.source_names(row.file) if row else None))
        self.review_note.setText(self.review.summary()); set_kind(self.review_note, {"ok": "ok", "warn": "warn", "err": "err"}[self.review.level] if self.review.rows else "")
        self.warning.setText("\n".join(w for w in [backend.submission_warning(self.session.info, self.session.reports), *backend.queue_problems(self.session.info, self.session.reports), *self.source_checks()] if w))

    def source_checks(self) -> list:
        """Charge and spin of the chosen system's sources that need a look before running (import defaults, impossible spin, charged QE states)."""
        from scope.gui import systems
        row = next((r for r in self.session.systems() if r.name == self.system.currentText() and r.file), None)
        return systems.run_checks(row.file, sorted({r.software for r in self.session.reports if r.ok})) if row else []

    def start(self) -> None:
        s = self.session
        valid = [r for r in s.reports if r.ok]
        if not s.info or not self.system.currentText() or not valid:
            QMessageBox.information(self, "Nothing to run", "Choose an environment, a system and at least one valid input file."); return
        if self.running(): QMessageBox.information(self, "A run is in progress", "Wait for the current run to end, or stop it first: two runs on one system can overwrite each other's results."); return
        other = backend.active_local_run(s.info.filepath, self.system.currentText())
        if other: QMessageBox.information(self, "This system is already running", f"'{other['system']}' is already being run from this environment (started {time.strftime('%H:%M', time.localtime(other['started']))}, perhaps from another workspace or window). Two runs on one system overwrite each other's results: wait for it to end."); return
        checks = self.source_checks() if s.info.scheduler != "local" else []          ## a local environment never writes inputs: the label warns, no question
        if checks and QMessageBox.question(self, "Check charge and spin", "\n\n".join(checks[:6]) + ("\n…" if len(checks) > 6 else "") + "\n\nRun anyway?") != QMessageBox.Yes: return
        warning = backend.submission_warning(s.info, valid)
        if warning and QMessageBox.question(self, "Jobs will be submitted", warning + "\n\nContinue?") != QMessageBox.Yes: return
        record = backend.start_detached_local(s.info.filepath, self.system.currentText(), [r.path for r in valid], self.quiet.isChecked(), self.verbose.isChecked(), self.errors.isChecked())
        self.attach(record)

    ##### following a run: the run itself lives outside this window #####
    def attach(self, record: dict, note: str="") -> None:
        """Starts following a run (new, or found again when the window was reopened) by reading its log file."""
        self.record, self.offset = record, 0
        import time as _t
        self.log.clear(); self.log.appendPlainText(f"$ {record['command']}   (started {_t.strftime('%H:%M:%S', _t.localtime(record['started']))})\n" + (note + "\n" if note else "") + "This run keeps going if you close this window.\n")
        self.run_btn.setEnabled(False); self.stop_btn.setEnabled(True); self.status.setText("Running…")
        self.timer.start(400); self.tick()

    def tick(self) -> None:
        if not self.record: return
        text, self.offset = backend.read_log(self.record["log"], self.offset)
        if text.strip("\n"): self.log.appendPlainText(text.rstrip("\n"))
        state, code = backend.run_state(self.record)
        if state != "running": self.finish(state, code)

    def finish(self, state: str, code: "int | None") -> None:
        self.timer.stop(); text, self.offset = backend.read_log(self.record["log"], self.offset, final=True)
        if text.strip("\n"): self.log.appendPlainText(text.rstrip("\n"))
        self.run_btn.setEnabled(True); self.stop_btn.setEnabled(False)
        backend.mark_seen(self.record["id"])
        if state == "finished": self.status.setText(f"Finished with exit code {code}")
        else: self.status.setText("The run ended without finishing (it was stopped or killed, or the computer restarted). Press Run again: SCOPE continues where it stopped.")
        if state == "finished" and code == 0: self.session.mark("ran")
        self.session.systemsChanged.emit()

    def reattach(self) -> None:
        """Follows again the latest run of this workspace's environment that is still running, or shows the end of one that finished while it was not shown."""
        env = self.session.info.filepath if self.session.info else ""
        for record in reversed(backend.load_runs()):
            if record.get("kind") != "local" or record.get("seen") or not backend.record_belongs(record, env, self.accept_legacy): continue
            state, code = backend.run_state(record)
            self.attach(record, note="Found again: this run was started earlier." + ("" if state == "running" else " It ended while it was not shown."))
            return

    def detach(self) -> None:
        """Stops following the run (when another workspace is shown). The run goes on and is not marked as seen, so it is found again later."""
        self.timer.stop(); self.record, self.offset = None, 0
        self.log.clear(); self.run_btn.setEnabled(True); self.stop_btn.setEnabled(False); self.status.setText("Idle")

    def stop(self) -> None:
        if self.record and backend.stop_run(self.record): self.status.setText("Stopping…")

    def running(self) -> bool:
        return bool(self.record and self.timer.isActive())

###################
### Main window ###
###################
STEPS = [("environment", "Environment", "Say where your files live", "1 ·"), ("systems", "Systems", "Bring in the molecules to compute", "2 ·"), ("pipeline", "Pipeline", "Describe what to compute, and in what order", "3 ·"),
         ("run", "Run here", "Run SCOPE on this computer (the Runs page lists every run, here and on clusters)", "4 ·"), ("cluster", "Cluster", "Run on a remote cluster instead of this computer", "5 ·"),
         ("results", "Results", "See what SCOPE computed and registered (read-only)", "6 ·")]

class Page(QWidget):
    """One step: title, one-line purpose, a link to its manual section, the content, and Back / Next buttons."""
    def __init__(self, number: int, key: str, title: str, subtitle: str, body: QWidget, window: "MainWindow"):
        super().__init__()
        self.key = key
        head  = QLabel(f"Step {number} of {len(STEPS)}"); head.setObjectName("pagesub")
        name  = QLabel(title); name.setObjectName("pagetitle")
        sub   = QLabel(subtitle); sub.setObjectName("pagesub"); sub.setWordWrap(True)                 ## wraps instead of setting the window's width
        help_ = QPushButton("Manual: what does this step do?"); help_.clicked.connect(lambda: window.open_manual(STEPS[number - 1][3]))
        top   = QHBoxLayout(); col = QVBoxLayout(); col.setSpacing(2); [col.addWidget(x) for x in (head, name, sub)]; top.addLayout(col, 1); top.addWidget(help_, 0, Qt.AlignTop)
        foot  = QHBoxLayout(); foot.addStretch(1)
        if number > 1:
            back = QPushButton(f"←  {STEPS[number - 2][1]}"); back.clicked.connect(lambda: window.go(number - 2)); foot.addWidget(back)
        if number < len(STEPS):
            nxt = QPushButton(f"Next: {STEPS[number][1]}  →"); nxt.setProperty("primary", True); nxt.clicked.connect(lambda: window.go(number)); foot.addWidget(nxt)
        if not isinstance(body, QScrollArea):
            area = QScrollArea(); area.setWidgetResizable(True); area.setFrameShape(QFrame.NoFrame); area.setWidget(body); body = area
        lay = QVBoxLayout(self); lay.setContentsMargins(26, 20, 26, 16); lay.setSpacing(12); lay.addLayout(top); lay.addWidget(body, 1); lay.addLayout(foot)

def status_row(glyph: str, colour: str, main: str, sub: str="") -> str:
    """One line of the sidebar status card: a coloured sign, the state, and a quieter note on the right (rich text, never wrapped)."""
    c = theme.colors(); sub = sub if len(sub) <= 18 else sub[:17] + "…"
    return (f'<table width="100%" cellspacing="0" cellpadding="0"><tr><td width="18" style="color:{colour}; font-size:13px">{glyph}</td>'
            f'<td style="color:{c["sidebar_text"]}; white-space:nowrap">{main}</td><td align="right" style="color:{c["sidebar_sub"]}; font-size:11px; white-space:nowrap">{sub}</td></tr></table>')

class ClickLabel(QLabel):
    """A label that can be clicked."""
    clicked = Signal()
    def mousePressEvent(self, event) -> None:
        self.clicked.emit(); super().mousePressEvent(event)

class LocalScopeDialog(QDialog):
    """Details of the SCOPE installation on this computer, with a copyable text and a button to check again."""
    def __init__(self, parent: QWidget, window: "MainWindow"):
        super().__init__(parent); self.window_ = window
        self.setWindowTitle("SCOPE on this computer"); theme.fit(self, 760, 470)
        self.text = QPlainTextEdit(); self.text.setReadOnly(True); mono = self.text.font(); mono.setFamily("Menlo"); self.text.setFont(mono); self.text.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        again, copy, close = QPushButton("Check again"), QPushButton("Copy"), QPushButton("Close")
        again.clicked.connect(window.check_local); copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(self.text.toPlainText())); close.clicked.connect(self.accept)
        row = QHBoxLayout(); row.addWidget(again); row.addWidget(copy); row.addStretch(1); row.addWidget(close)
        lay = QVBoxLayout(self); lay.addWidget(self.text, 1); lay.addLayout(row)
        window.localChecked.connect(self.refresh); self.refresh()

    def refresh(self) -> None:
        info = self.window_.local; glyph = {"ok": "✓", "warn": "!", "fail": "✗"}
        lines = [f"{glyph[s]}  {name:<24} {detail}" for s, name, detail in info.report()]
        if info.state != "green": lines += ["", backend.INSTALL_HINT]
        self.text.setPlainText("\n".join(lines))

class MainWindow(QMainWindow):
    """Left bar with the six steps, a manual and a theme switch; the selected step fills the rest of the window."""
    localChecked   = Signal()
    updatesChecked = Signal()

    def __init__(self, env_path: str=None):
        super().__init__()
        self.local, self.local_checked_at, self.local_task = backend.LocalScope(), 0.0, None
        self.update_status, self.update_task, self.update_repo, self.updated, self.update_message = None, None, None, False, ""     ## update_repo None: the checkout SCOPE is imported from
        self.setWindowTitle("SCOPE"); theme.fit(self, 1240, 800)
        self.session = Session()
        theme.apply(QApplication.instance(), backend.load_gui_config().get("theme", "auto"))
        self.env_tab, self.sys_tab, self.pipe_tab, self.run_tab = EnvironmentTab(self.session), SystemsTab(self.session), PipelineTab(self.session), RunTab(self.session)
        from scope.gui.remote_tab import RemoteTab
        from scope.gui.manual import ManualPage
        self.remote_tab, self.manual = RemoteTab(self.session), ManualPage()
        scroll = QScrollArea(); scroll.setWidgetResizable(True); scroll.setFrameShape(QFrame.NoFrame); scroll.setWidget(self.remote_tab)       ## the Cluster page is tall: scroll instead of squeezing
        from scope.gui.results_page import ResultsTab
        self.results_tab = ResultsTab(self.session, self)
        bodies  = [self.env_tab, self.sys_tab, self.pipe_tab, self.run_tab, scroll, self.results_tab]
        self.tabs = QStackedWidget()                                  ## kept under this name: it used to be a QTabWidget
        self.pages = [Page(i + 1, key, title, sub, body, self) for i, ((key, title, sub, _), body) in enumerate(zip(STEPS, bodies))]
        for page in self.pages: self.tabs.addWidget(page)
        manual_page = QWidget(); ml = QVBoxLayout(manual_page); ml.setContentsMargins(26, 20, 26, 16); title = QLabel("Manual"); title.setObjectName("pagetitle"); ml.addWidget(title); ml.addWidget(self.manual, 1)
        self.tabs.addWidget(manual_page)
        from scope.gui.runs_page import RunsPage
        self.runs_page = RunsPage(self); runs_wrap = QWidget(); rl_ = QVBoxLayout(runs_wrap); rl_.setContentsMargins(26, 20, 26, 16); runs_title = QLabel("Runs"); runs_title.setObjectName("pagetitle")
        runs_sub = QLabel("Every run of every workspace, on this computer and on the clusters. Double-click a run to show it in its workspace."); runs_sub.setObjectName("pagesub"); runs_sub.setWordWrap(True)
        rl_.addWidget(runs_title); rl_.addWidget(runs_sub); rl_.addWidget(self.runs_page, 1); self.tabs.addWidget(runs_wrap)                 ## index len(STEPS) + 1 (the manual stays at len(STEPS))

        side = QFrame(); side.setObjectName("sidebar"); side.setFixedWidth(240); sl = QVBoxLayout(side); sl.setContentsMargins(0, 22, 0, 16); sl.setSpacing(2)
        brand = QLabel("SCOPE"); brand.setObjectName("brand"); brandsub = QLabel("workflow assistant"); brandsub.setObjectName("brandsub")
        bl = QVBoxLayout(); bl.setContentsMargins(18, 0, 18, 0); bl.setSpacing(0); bl.addWidget(brand); bl.addWidget(brandsub); sl.addLayout(bl); sl.addSpacing(14)
        self.local_label = ClickLabel(); self.local_label.setCursor(Qt.PointingHandCursor); self.local_label.setObjectName("statusrow"); self.local_label.setTextFormat(Qt.RichText); self.local_label.clicked.connect(self.show_local)
        self.update_label = ClickLabel(); self.update_label.setCursor(Qt.PointingHandCursor); self.update_label.setObjectName("statusrow"); self.update_label.setTextFormat(Qt.RichText); self.update_label.clicked.connect(self.show_updates); self.update_label.hide()
        card = QFrame(); card.setObjectName("statuscard"); cl = QVBoxLayout(card); cl.setContentsMargins(6, 6, 6, 6); cl.setSpacing(0); cl.addWidget(self.local_label); cl.addWidget(self.update_label)
        cw = QHBoxLayout(); cw.setContentsMargins(14, 0, 14, 0); cw.addWidget(card); sl.addLayout(cw); sl.addSpacing(20)
        ws_label = QLabel("WORKSPACE"); ws_label.setObjectName("wslabel")
        self.ws_combo = QComboBox(); self.ws_combo.setObjectName("wscombo"); self.ws_combo.setToolTip("The project shown: its environment, input files and project on the cluster. Runs keep going whichever workspace is shown.")
        self.ws_combo.setMinimumContentsLength(8); self.ws_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.ws_new_btn = QPushButton("+"); self.ws_new_btn.setObjectName("wsbtn"); self.ws_new_btn.setFixedWidth(28); self.ws_new_btn.setToolTip("New workspace"); self.ws_new_btn.clicked.connect(self.new_workspace)
        self.ws_menu_btn = QPushButton("⋯"); self.ws_menu_btn.setObjectName("wsbtn"); self.ws_menu_btn.setFixedWidth(28); self.ws_menu_btn.setToolTip("Rename or delete this workspace")
        ws_menu = QMenu(self); ws_menu.addAction("Rename this workspace…", self.rename_workspace); ws_menu.addAction("Delete this workspace…", self.delete_workspace); ws_menu.addSeparator()
        ws_menu.addAction("Export this workspace…", self.export_workspace); ws_menu.addAction("Import a workspace…", self.import_workspace); self.ws_menu_btn.setMenu(ws_menu)
        wl = QVBoxLayout(); wl.setContentsMargins(14, 0, 14, 14); wl.setSpacing(6); wl.addWidget(ws_label); wr = QHBoxLayout(); wr.setSpacing(4); wr.addWidget(self.ws_combo, 1); wr.addWidget(self.ws_new_btn); wr.addWidget(self.ws_menu_btn); wl.addLayout(wr); sl.addLayout(wl)
        def separator() -> QFrame:
            line = QFrame(); line.setObjectName("sidesep"); line.setFixedHeight(1); return line
        sl.addWidget(separator()); sl.addSpacing(8)
        self.group, self.step_buttons = QButtonGroup(self), []
        for i, (key, title, _, _) in enumerate(STEPS):
            b = QPushButton(); b.setObjectName("step"); b.setCheckable(True); b.setCursor(Qt.PointingHandCursor); b.clicked.connect(lambda _=False, i=i: self.go(i)); self.group.addButton(b, i); self.step_buttons.append(b); sl.addWidget(b)
        sl.addSpacing(8); sl.addWidget(separator()); sl.addSpacing(8)
        self.runs_btn = QPushButton("▶   Runs"); self.runs_btn.setObjectName("step"); self.runs_btn.setCheckable(True); self.runs_btn.setCursor(Qt.PointingHandCursor); self.runs_btn.setToolTip("Every run of every workspace, here and on the clusters")
        self.runs_btn.clicked.connect(lambda: self.go(len(STEPS) + 1)); self.group.addButton(self.runs_btn, len(STEPS) + 1); sl.addWidget(self.runs_btn)
        self.manual_btn = QPushButton("?   Manual"); self.manual_btn.setObjectName("step"); self.manual_btn.setCheckable(True); self.manual_btn.setCursor(Qt.PointingHandCursor); self.manual_btn.clicked.connect(lambda: self.open_manual()); self.group.addButton(self.manual_btn, len(STEPS)); sl.addWidget(self.manual_btn)
        sl.addStretch(1)
        self.badge = QLabel(); self.badge.setObjectName("badge"); self.badge.setWordWrap(True); bw = QHBoxLayout(); bw.setContentsMargins(14, 0, 14, 0); bw.addWidget(self.badge); sl.addLayout(bw)
        self.theme_btn = QPushButton(); self.theme_btn.setObjectName("themebtn"); self.theme_btn.setCursor(Qt.PointingHandCursor); self.theme_btn.clicked.connect(self.cycle_theme)
        tw = QHBoxLayout(); tw.setContentsMargins(14, 8, 14, 0); tw.addWidget(self.theme_btn); tw.addStretch(1); sl.addLayout(tw)

        side_area = QScrollArea(); side_area.setWidgetResizable(True); side_area.setFrameShape(QFrame.NoFrame); side_area.setFixedWidth(240); side_area.setWidget(side)        ## scrolls on a short screen instead of making the window taller
        side_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff); side_area.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        root = QWidget(); rl = QHBoxLayout(root); rl.setContentsMargins(0, 0, 0, 0); rl.setSpacing(0); rl.addWidget(side_area); rl.addWidget(self.tabs, 1); self.setCentralWidget(root)
        self.statusBar().showMessage("Local mode: no scheduler is used unless the environment says so.")
        for signal in (self.session.envChanged, self.session.systemsChanged, self.session.inputsChanged, self.session.progressChanged): signal.connect(self.update_steps)
        theme.on_change(self.on_theme); theme.on_change(self.render_local); theme.on_change(self.render_updates); self.on_theme(); self.render_local()
        QGuiApplication.instance().applicationStateChanged.connect(self.on_app_state)
        self.check_local(); self.check_updates(fetch=updates.due())            ## GitHub is asked only once the user allowed the daily check
        self.go(0); self.update_steps()
        self.loading, self.workspace = False, None
        for signal in (self.session.envChanged, self.session.inputsChanged, self.remote_tab.projectChanged): signal.connect(self.save_workspace)
        self.ws_combo.currentTextChanged.connect(self.switch_workspace)
        self.load_workspace(workspaces.ensure(), env_override=env_path)

    def check_local(self) -> None:
        """Asks, in a worker thread, whether SCOPE can run from this computer (the same question every run depends on). The version shown is read from the installation each time."""
        if self.local_task is not None: return
        self.local_label.setText(status_row("●", theme.colors()["sidebar_sub"], "SCOPE", "checking…"))
        task = Task(backend.detect_local_scope); self.local_task = task
        task.signals.done.connect(self.local_done); task.signals.failed.connect(lambda m: self.local_done(backend.LocalScope(probe_error=m)))
        QThreadPool.globalInstance().start(task)

    def local_done(self, info) -> None:
        self.local, self.local_checked_at, self.local_task = info, time.time(), None
        self.render_local(); self.localChecked.emit()

    def render_local(self) -> None:
        """Draws the light and the installed version under the SCOPE title: green active, amber active but worth a look, red not usable."""
        c = theme.colors(); info = self.local; colour = {"green": c["ok"], "amber": c["warn"], "red": c["err"]}[info.state] if (info.runs_ok or info.probe_error or info.python) else c["sidebar_sub"]
        if not (info.python or info.probe_error): return                                   # still checking
        word = "active" if info.runs_ok else ("not installed" if not info.probe_error else "check failed")
        self.local_label.setText(status_row("●", colour, f"SCOPE v{info.scope_version}" if info.scope_version else "SCOPE", word))
        self.local_label.setToolTip("Click for details.\n" + "\n".join(f"{name}: {detail}" for s, name, detail in info.report()[:3]))

    def show_local(self) -> None:
        LocalScopeDialog(self, self).exec()

    def on_app_state(self, state) -> None:
        """Checks again when the window comes back to the front after a while, so an upgrade of SCOPE shows without restarting."""
        if state == Qt.ApplicationActive and time.time() - self.local_checked_at > 120: self.check_local()
        if state == Qt.ApplicationActive and updates.due(): self.check_updates(fetch=True)

    ##### updates of SCOPE #####
    def check_updates(self, fetch: bool=False) -> None:
        """Compares this copy of SCOPE with GitHub in a worker thread: with fetch=True GitHub is asked (network), otherwise only what the last check brought is used."""
        if self.update_task is not None: return
        if fetch: self.update_label.setText(status_row("↻", theme.colors()["sidebar_sub"], "Updates", "checking…")); self.update_label.show()
        repo = self.update_repo
        task = Task(lambda: updates.status(repo, fetch=fetch)); self.update_task = task
        task.signals.done.connect(self.updates_done); task.signals.failed.connect(lambda m: self.updates_done(updates.UpdateStatus(repo=repo or "", error=m)))
        QThreadPool.globalInstance().start(task); self.updatesChecked.emit()

    def updates_done(self, st) -> None:
        self.update_status, self.update_task = st, None
        if st.fetched: updates.save_setting(last=st.checked)                 ## also after a failure: the daily check does not retry at every start
        self.render_updates(); self.updatesChecked.emit()

    def render_updates(self) -> None:
        """The line under the SCOPE light: updates found (accent), up to date (quiet), check failed (amber), or the question whether to check at all."""
        st, c = self.update_status, theme.colors()
        if self.update_task is not None and st is None: return
        if st is None or not st.repo: self.update_label.hide(); return
        kind, text = st.summary(); enabled = updates.setting().get("enabled")
        t = st.followed() or next((x for x in st.targets if x.exists), None); ref = t.ref if t else ""
        if self.updated:                          kind, main, sub = "new", "Restart to update", ""
        elif enabled is None and kind != "new":   kind, main, sub = "ask", "Check for updates?", ""
        elif kind == "new":                       main, sub = f"{t.behind} update{'s' if t.behind > 1 else ''}", ref
        elif kind == "warn":                      main, sub = "Update check failed", ""
        elif text.startswith("Up to date"):       main, sub = "Up to date", ref
        else:                                     main, sub = text, ""
        colour = {"new": c["accent"], "ask": c["accent"], "warn": c["warn"]}.get(kind, c["sidebar_sub"]); glyph = {"new": "↑", "warn": "!"}.get(kind, "↻")
        self.update_label.setText(status_row(glyph, colour, main, sub)); self.update_label.show()
        tip = {None: "The window does not contact GitHub until you allow it.", False: "The daily check is off: click to check now or turn it on.", True: "Checked once a day."}[enabled]
        self.update_label.setToolTip(f"{text}. {tip}\nClick for details: what is new on GitHub, the daily check, and Update.")

    def show_updates(self) -> None:
        from scope.gui.update_view import UpdatesDialog
        UpdatesDialog(self, self).exec()

    def apply_update(self) -> None:
        """Moves this copy forward (fast-forward only) in a worker thread; updates.update checks again that nothing local is affected."""
        if self.update_task is not None or not self.update_status: return
        repo = self.update_status.repo; task = Task(lambda: updates.update(repo)); self.update_task = task
        task.signals.done.connect(self.update_applied); task.signals.failed.connect(lambda m: self.update_applied((False, f"Update failed: {m}", False)))
        QThreadPool.globalInstance().start(task); self.updatesChecked.emit()

    def update_applied(self, result) -> None:
        ok, message, recipe = result; self.update_task = None; self.updated = self.updated or ok
        if ok and recipe: message += ' The installation recipe changed: start the window with ./scope-gui, which reinstalls by itself (or run pip install -e "core[gui]").'
        if ok: message += " Restart the window to use the new code; runs keep going."
        self.update_message = message; self.check_updates(fetch=False)

    def restart(self) -> None:
        """Closes the window (asking first if a run is shown, as usual) and opens a new one with the code now on disk."""
        from PySide6.QtCore import QProcess
        if self.close(): QProcess.startDetached(sys.executable, ["-c", "from scope.cli.main import main; main()", "gui"])

    def go(self, index: int) -> None:
        """Shows step `index` (0-based; len(STEPS) is the manual)."""
        self.tabs.setCurrentIndex(index)
        button = self.group.button(index)
        if button: button.setChecked(True)

    def show_step(self, key: str) -> None:
        self.go([s[0] for s in STEPS].index(key))

    def open_manual(self, section: str=None) -> None:
        if section: self.manual.show_section(section)
        self.go(len(STEPS))

    def step_done(self, key: str) -> bool:
        s = self.session
        if key == "environment": return s.info is not None and not s.info.missing
        if key == "systems":     return any(r.file for r in s.systems())
        if key == "pipeline":    return any(r.ok for r in s.reports)
        if key == "run":         return s.progress["ran"]
        if key == "cluster":     return s.progress["cluster"]
        if key == "results":     return self.results_tab.loaded is not None
        return False

    def update_steps(self) -> None:
        for (key, title, _, _), button in zip(STEPS, self.step_buttons):
            done = self.step_done(key)
            button.setText(f"{'✓' if done else '○'}   {title}")
        i = self.session.info
        self.badge.setText(f"{i.name}\n{i.scheduler} environment" if i else "No environment yet")

    def cycle_theme(self) -> None:
        order = ["auto", "light", "dark"]
        new = order[(order.index(theme.preference()) + 1) % 3]
        backend.save_gui_config({"theme": new})
        theme.apply(QApplication.instance(), new)

    def on_theme(self) -> None:
        glyph = {"auto": "◐", "light": "☀", "dark": "☾"}[theme.preference()]
        self.theme_btn.setText(f"{glyph}  Theme: {theme.preference().capitalize()}")
        self.pipe_tab.refresh()                                           ## the graph and the status colours are drawn by hand

    ##### workspaces #####
    def refresh_workspaces(self) -> None:
        self.ws_combo.blockSignals(True); self.ws_combo.clear(); self.ws_combo.addItems(workspaces.list_names())
        if self.workspace: self.ws_combo.setCurrentText(self.workspace.name)
        self.ws_combo.blockSignals(False)

    def load_workspace(self, ws: "workspaces.Workspace", env_override: str=None) -> None:
        """Shows a workspace: its environment, input files, cluster connection and project on the cluster, and its run if one is active.
        Runs of the workspace shown before keep going; they are found again when it is shown again."""
        self.loading = True
        try:
            self.run_tab.detach(); self.remote_tab.stop_watching(); self.session.clear()
            path = env_override or ws.env_path
            if path and os.path.isfile(path): self.env_tab.load(path) if env_override else self.try_last(path)
            elif ws.env_path: self.statusBar().showMessage(f"The environment of workspace '{ws.name}' was not found: {ws.env_path}", 15000)
            if self.session.info is None: self.env_tab.name.setText(workspaces.file_name(ws.name)[:-5])             ## a proposed environment name for an empty workspace
            if ws.inputs: self.session.add_inputs(ws.inputs)                                    ## a file that no longer exists shows as an error row, it is not dropped
            self.remote_tab.loading_project = True; self.remote_tab.select_profile(ws.profile); self.remote_tab.loading_project = False
            root, env = workspaces.remote_fields(ws, self.remote_tab.profiles.get(ws.profile))
            self.remote_tab.set_project(root, env, workspaces.suggested_remote_root(ws), getattr(ws, "remote_folders", {}))
            self.workspace = ws; workspaces.set_active(ws.name); self.refresh_workspaces()
            self.run_tab.accept_legacy = ws.legacy; self.run_tab.reattach(); self.update_shared()
            self.setWindowTitle(f"SCOPE — {ws.name}"); self.ws_combo.setToolTip(f"Workspace '{ws.name}': its environment, input files and project on the cluster. Runs keep going whichever workspace is shown.")
        finally:
            self.loading = False
        if env_override: self.save_workspace()
        self.update_steps()

    def save_workspace(self) -> None:
        """Writes what the window shows into the active workspace (called when the environment, the inputs or the cluster project change)."""
        if self.loading or self.workspace is None: return
        ws = self.workspace
        ws.env_path = self.session.info.filepath if self.session.info else ""
        ws.inputs   = [r.path for r in self.session.reports]
        ws.profile  = self.remote_tab.chooser.currentText() if self.remote_tab.chooser.currentIndex() >= 0 else ""
        ws.remote_root, ws.remote_env = self.remote_tab.project(); ws.remote_folders = dict(self.remote_tab.folders)
        try: workspaces.save(ws)
        except OSError as exc: self.statusBar().showMessage(f"Could not save workspace '{ws.name}': {exc}", 15000)
        self.update_shared()

    def update_shared(self) -> None:
        """Warns on the Cluster page when another workspace uses the same cluster environment file on the same cluster."""
        if self.workspace is None: return
        prof = self.remote_tab.profiles.get(self.remote_tab.chooser.currentText()) if self.remote_tab.chooser.currentIndex() >= 0 else None
        _, env = self.remote_tab.project()
        self.remote_tab.set_shared(workspaces.sharing(self.workspace.name, prof.host if prof else "", env, self.remote_tab.profiles, prof.user if prof else "", prof.port if prof else ""))

    def show_run(self, row) -> None:
        """Shows a run listed on the Runs page in its workspace: a run on this computer on the Run page, a cluster run on the Cluster page (followed)."""
        if row.names and (self.workspace is None or self.workspace.name not in row.names) and row.names[0] in workspaces.list_names(): self.switch_workspace(row.names[0])
        if row.record is not None:
            if self.run_tab.record is None or self.run_tab.record.get("id") != row.record["id"]: self.run_tab.attach(row.record, note="Shown from the Runs page.")
            self.show_step("run")
        else:
            self.show_step("cluster"); self.remote_tab.stop_watching(); self.remote_tab.begin_watch(row.profile, row.system, row.log, f"Following the run of '{row.system}' on {row.where}.")

    def export_workspace(self) -> None:
        import json
        self.save_workspace(); ws = self.workspace
        path, _ = QFileDialog.getSaveFileName(self, "Export workspace", os.path.join(os.path.expanduser("~"), workspaces.file_name(ws.name)[:-5] + ".scopews.json"), "SCOPE workspace (*.json)")
        if not path: return
        data = workspaces.export_data(ws, self.remote_tab.profiles.get(ws.profile))
        try:
            with open(path, "w") as fh: json.dump(data, fh, indent=2)
        except OSError as exc: QMessageBox.warning(self, "Not exported", str(exc)); return
        self.statusBar().showMessage(f"Workspace '{ws.name}' exported to {path} (paths, input list and cluster connection; no project file is copied).", 15000)

    def import_workspace(self) -> None:
        import json
        from scope.gui import remote
        path, _ = QFileDialog.getOpenFileName(self, "Import workspace", os.path.expanduser("~"), "SCOPE workspace (*.json)")
        if not path: return
        try:
            with open(path) as fh: ws, notes = workspaces.import_data(json.load(fh), remote.load_profiles())
        except (OSError, ValueError) as exc: QMessageBox.warning(self, "Not imported", str(exc)); return
        self.remote_tab.profiles = remote.load_profiles(); self.remote_tab.loading_project = True; self.remote_tab.reload_chooser(); self.remote_tab.loading_project = False
        self.save_workspace(); self.load_workspace(ws)
        if notes: QMessageBox.information(self, "Workspace imported", "\n\n".join(notes))

    def switch_workspace(self, name: str) -> None:
        if self.loading or not name or (self.workspace and name == self.workspace.name): return
        ws = workspaces.load(name)
        if ws is None: QMessageBox.warning(self, "Workspace not found", f"The workspace '{name}' could not be read."); self.refresh_workspaces(); return
        following = self.run_tab.record["system"] if self.run_tab.running() else ""
        self.save_workspace(); old = self.workspace.name if self.workspace else ""
        self.load_workspace(ws)
        if following: self.statusBar().showMessage(f"The run of '{following}' keeps going. It is shown again when you come back to '{old}'.", 10000)

    def new_workspace(self) -> None:
        name, ok = QInputDialog.getText(self, "New workspace", "Name of the new workspace (for instance the molecule or the project):")
        if not ok or not name.strip(): return
        try: ws = workspaces.create(name, profile=self.workspace.profile if self.workspace else "")
        except ValueError as exc: QMessageBox.warning(self, "Workspace not created", str(exc)); return
        self.save_workspace(); self.load_workspace(ws); self.go(0)

    def rename_workspace(self) -> None:
        old = self.workspace.name
        name, ok = QInputDialog.getText(self, "Rename workspace", "New name:", text=old)
        if not ok or not name.strip() or name.strip() == old: return
        self.save_workspace()
        try: self.workspace = workspaces.rename(old, name)
        except ValueError as exc: QMessageBox.warning(self, "Workspace not renamed", str(exc)); return
        self.refresh_workspaces(); self.setWindowTitle(f"SCOPE — {self.workspace.name}")

    def delete_workspace(self) -> None:
        names = workspaces.list_names(); current = self.workspace.name
        if len(names) <= 1: QMessageBox.information(self, "Last workspace", "This is the only workspace, so it cannot be deleted."); return
        if QMessageBox.question(self, "Delete workspace", f"Delete the workspace '{current}'?\n\nOnly the workspace is removed from this window. Its environment, systems, input files, runs and everything on the cluster stay as they are.") != QMessageBox.Yes: return
        self.save_workspace(); self.load_workspace(workspaces.load(next(n for n in names if n != current)))
        workspaces.delete(current); self.refresh_workspaces()

    def try_last(self, path: str) -> None:
        try: env, info = backend.load_environment(path)
        except Exception: return
        self.session.set_environment(env, info)

    def close_choice(self) -> str:
        """Asks what to do with an active run when the window is closed: 'keep' (default), 'stop' or 'cancel'."""
        box = QMessageBox(self); box.setWindowTitle("A run is in progress"); box.setIcon(QMessageBox.Question)
        box.setText("A scope run is still active.\n\nIt keeps running on its own if you close this window. When you open the window again it finds the run and shows its log.")
        keep = box.addButton("Close, keep it running", QMessageBox.AcceptRole); stop = box.addButton("Stop it and close", QMessageBox.DestructiveRole); box.addButton(QMessageBox.Cancel)
        box.exec(); chosen = box.clickedButton()
        return "keep" if chosen is keep else ("stop" if chosen is stop else "cancel")

    def closeEvent(self, event) -> None:
        """Closing the window never stops a run by itself: runs live outside it. If one is active the user chooses to leave it running (default) or to stop it."""
        if self.run_tab.running():
            choice = self.close_choice()
            if choice == "stop": self.run_tab.stop()
            elif choice != "keep": event.ignore(); return
        if not self.results_tab.close_jupyter(): event.ignore(); return                  ## the Jupyter Lab started from the Results page: stop it, or keep it
        self.save_workspace(); self.run_tab.timer.stop(); self.remote_tab.stop_watching()
        event.accept()

def main(env_path: str=None, check: bool=False) -> int:
    """Starts the GUI and returns the exit code of the Qt event loop. With check=True the window is built, one line is printed and the function returns 0 (no event loop)."""
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("SCOPE")
    win = MainWindow(env_path)
    try:
        if check:
            import PySide6
            print(f"SCOPE GUI OK  python={sys.executable}  PySide6={PySide6.__version__}", flush=True); return 0
        win.show()
        win.raise_(); win.activateWindow()                            ## a GUI started from a terminal on macOS otherwise opens behind the other applications
        print("SCOPE GUI started. If you do not see the window, look for 'Python' in the Dock or press Cmd+Tab.", flush=True)
        return app.exec()
    finally:
        # Destroy the window and its child widgets together while QApplication is still alive.
        win.deleteLater()
        QCoreApplication.sendPostedEvents(win, QEvent.DeferredDelete)
