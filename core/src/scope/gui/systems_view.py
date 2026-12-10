"""Systems page: the System → Source tree, local system management, and a
window per item (double-click) with SCOPE's description, the structure and the charge and spin of a source (totals, per atom,
connectivity). The logic is in scope.gui.systems; this module only shows it."""
import os
from html import escape
from PySide6.QtCore    import QModelIndex, QPersistentModelIndex, Qt, QSignalBlocker, QThreadPool, Signal
from PySide6.QtGui     import QBrush, QColor, QFont, QIntValidator
from PySide6.QtWidgets import (QAbstractItemView, QBoxLayout, QButtonGroup, QComboBox, QDialog, QFileDialog, QFormLayout, QFrame, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QInputDialog, QLabel,
                               QLineEdit, QMenu, QMessageBox, QPlainTextEdit, QPushButton, QRadioButton, QScrollArea, QSpinBox, QTableWidget, QTableWidgetItem,
                               QSizePolicy, QStyle, QStyleOptionViewItem, QToolButton, QToolTip, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)
from scope.gui import backend, systems, theme
from scope.gui.tasks import Task
from scope.gui.theme import set_kind

ROLE = Qt.UserRole
POPULATED = ROLE + 1

def multiplicity_label(spin: int) -> str:
    label = f"multiplicity {spin + 1}"
    name = systems.multiplicity_word(spin + 1)
    return label if name == label else f"{label} ({name})"

class SystemsHeader(QHeaderView):
    """Uses the charge and spin column headers as buttons for the checked sources."""
    def __init__(self, columns: list, tree: QTreeWidget):
        super().__init__(Qt.Horizontal, tree)
        self.buttons = {col: QPushButton(columns[col], self.viewport()) for col in (1, 2)}
        for button in self.buttons.values():
            button.setStyleSheet("QPushButton { padding: 2px 6px; }")
            button.setToolTip(f"Edit {button.text().lower()} for the checked sources.")
        self.geometriesChanged.connect(self.place_buttons)
        self.sectionResized.connect(self.place_buttons)
        tree.horizontalScrollBar().valueChanged.connect(self.place_buttons)

    def initStyleOptionForIndex(self, option, section: int) -> None:
        super().initStyleOptionForIndex(option, section)
        if section in self.buttons: option.text = ""

    def place_buttons(self) -> None:
        for col, button in self.buttons.items():
            button.setGeometry(self.sectionViewportPosition(col) + 3, 2, self.sectionSize(col) - 6, self.viewport().height() - 4)

class SystemsTree(QTreeWidget):
    """Uses the row checkboxes for both modifier clicks and group selection."""
    groupToggled = Signal(object, bool)
    checksChanged = Signal()
    TOGGLE_MODIFIERS = Qt.ControlModifier | Qt.MetaModifier

    def __init__(self):
        super().__init__()
        self.skip_release = False
        self.checkbox_press = None
        self.range_anchor = QPersistentModelIndex()

    def checkable_siblings(self, item: QTreeWidgetItem) -> list:
        parent = item.parent() or self.invisibleRootItem()
        return [row for i in range(parent.childCount()) if (row := parent.child(i)).data(0, Qt.CheckStateRole) is not None]

    def check_range(self, item: QTreeWidgetItem, extend: bool) -> None:
        """Checks the range within one sibling group, including both endpoints."""
        siblings = self.checkable_siblings(item)
        anchor = self.itemFromIndex(QModelIndex(self.range_anchor)) if self.range_anchor.isValid() else None
        if anchor not in siblings:
            anchor = item
            self.range_anchor = QPersistentModelIndex(self.indexFromItem(item, 0))
        first, last = sorted((siblings.index(anchor), siblings.index(item)))
        with QSignalBlocker(self):
            for i, row in enumerate(siblings):
                if first <= i <= last: row.setCheckState(0, Qt.Checked)
                elif not extend: row.setCheckState(0, Qt.Unchecked)
        self.checksChanged.emit()

    def checkbox_rect(self, item: QTreeWidgetItem):
        option = QStyleOptionViewItem(); option.initFrom(self); option.widget = self
        option.rect = self.visualRect(self.indexFromItem(item, 0)); option.features = QStyleOptionViewItem.HasCheckIndicator
        return self.style().subElementRect(QStyle.SE_ItemViewItemCheckIndicator, option, self)

    def mousePressEvent(self, event) -> None:
        self.skip_release = False
        self.checkbox_press = None
        point = event.position().toPoint()
        item = self.itemAt(point)
        if event.button() == Qt.LeftButton and item is not None and item.data(0, Qt.CheckStateRole) is not None:
            toggle = bool(event.modifiers() & self.TOGGLE_MODIFIERS)
            shift = bool(event.modifiers() & Qt.ShiftModifier)
            if not shift: self.range_anchor = QPersistentModelIndex(self.indexFromItem(item, 0))
            if toggle or shift:
                self.setCurrentItem(item)
                if shift: self.check_range(item, extend=toggle)
                else: item.setCheckState(0, Qt.Unchecked if item.checkState(0) == Qt.Checked else Qt.Checked)
                self.skip_release = True; event.accept(); return
            if self.checkbox_rect(item).contains(point): self.checkbox_press = item, item.checkState(0) == Qt.Checked
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        point = event.position().toPoint()
        item = self.itemAt(point)
        if event.button() == Qt.LeftButton and item is not None and item.data(0, Qt.CheckStateRole) is not None:
            if event.modifiers() & (Qt.ShiftModifier | self.TOGGLE_MODIFIERS):
                self.skip_release = True; event.accept(); return
            if self.checkbox_rect(item).contains(point):
                was_checked = self.checkbox_press[1] if self.checkbox_press and self.checkbox_press[0] is item else item.checkState(0) == Qt.Checked
                self.checkbox_press = None; self.skip_release = True; self.groupToggled.emit(item, was_checked); event.accept(); return
        super().mouseDoubleClickEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self.skip_release:
            self.skip_release = False; event.accept(); return
        super().mouseReleaseEvent(event)

class AtomsDialog(QDialog):
    """Per-atom charges and spins of one source, with each atom's neighbours (SCOPE's connectivity). The totals are the sums, shown live."""
    def __init__(self, parent, session, system: str, source: object):
        super().__init__(parent); self.session, self.system, self.source_name = session, system, source.name
        self.setWindowTitle(f"Atoms of source '{source.name}'"); theme.fit(self, 720, 560)
        self.rows = systems.atom_rows(source); self.electrons = systems.electrons_of(source)
        self.table = QTableWidget(len(self.rows), 5); self.table.setHorizontalHeaderLabels(["#", "Element", "Charge", "Spin (2S)", "Bonded to"])
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch); self.table.verticalHeader().hide()
        labels = [r.label for r in self.rows]
        for i, r in enumerate(self.rows):
            fixed = [QTableWidgetItem(str(i + 1)), QTableWidgetItem(r.label)]
            for it in fixed: it.setFlags(it.flags() & ~Qt.ItemIsEditable)
            nb = QTableWidgetItem(", ".join(f"{labels[j]}{j + 1}" for j in r.neighbours) or "none"); nb.setFlags(nb.flags() & ~Qt.ItemIsEditable)
            for j, it in enumerate(fixed + [QTableWidgetItem(str(r.charge or 0)), QTableWidgetItem(str(r.spin or 0)), nb]): self.table.setItem(i, j, it)
        self.total = QLabel(); self.total.setWordWrap(True)
        note = QLabel("SCOPE keeps the charge and the spin on the atoms; the totals of the source (and of every state of it) are their sums. "
                      "Gaussian uses only the totals; Quantum ESPRESSO also starts the magnetisation from the atomic spins."); note.setWordWrap(True); note.setObjectName("pagesub")
        save, cancel = QPushButton("Save"), QPushButton("Cancel"); save.setProperty("primary", True); save.clicked.connect(self.save); cancel.clicked.connect(self.reject)
        row = QHBoxLayout(); row.addWidget(self.total, 1); row.addWidget(cancel); row.addWidget(save)
        lay = QVBoxLayout(self); lay.addWidget(note); lay.addWidget(self.table, 1); lay.addLayout(row)
        self.table.itemChanged.connect(self.update_total); self.update_total()

    def values(self) -> tuple:
        out = ([], [])
        for i in range(self.table.rowCount()):
            for k, col in ((0, 2), (1, 3)):
                text = (self.table.item(i, col).text() if self.table.item(i, col) else "0").strip() or "0"
                try: out[k].append(int(text))
                except ValueError: raise ValueError(f"Atom {i + 1}: '{text}' is not a whole number")
        return out

    def update_total(self) -> None:
        try: q, s = self.values()
        except ValueError as exc: self.total.setText(str(exc)); set_kind(self.total, "err"); return
        ok = systems.spin_parity_ok(self.electrons, sum(q), sum(s))
        self.total.setText(f"Total charge {sum(q):+d}, total 2S = {sum(s)} ({systems.multiplicity_word(sum(s) + 1)})" + ("" if ok is not False else f": {self.electrons - sum(q)} electrons cannot have this spin"))
        set_kind(self.total, "err" if ok is False else "")

    def save(self) -> None:
        try:
            q, s = self.values()
            systems.set_charge_spin(self.session.env, self.system, self.source_name, charges=q, spins=s, env_path=self.session.info.filepath)
        except Exception as exc: QMessageBox.warning(self, "Not saved", str(exc)); return
        self.accept()

class AdjacencyDialog(QDialog):
    """SCOPE's connectivity (adjacency) matrix of a source: a 1 where two atoms are bonded."""
    def __init__(self, parent, source: object):
        super().__init__(parent); self.setWindowTitle(f"Connectivity of source '{source.name}'"); theme.fit(self, 760, 640)
        adj = systems.adjacency(source); labels = list(getattr(source, "labels", []) or [])
        names = [f"{l}{i + 1}" for i, l in enumerate(labels)]
        self.table = QTableWidget(len(adj), len(adj)); self.table.setHorizontalHeaderLabels(names); self.table.setVerticalHeaderLabels(names)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers); self.table.horizontalHeader().setDefaultSectionSize(34)
        accent = QColor(theme.colors()["highlight"])
        for i, row in enumerate(adj):
            for j, v in enumerate(row):
                it = QTableWidgetItem("1" if v else ""); it.setTextAlignment(Qt.AlignCenter)
                if v: it.setBackground(QBrush(accent))
                self.table.setItem(i, j, it)
        bonds = sum(sum(r) for r in adj) // 2
        info = QLabel(f"{len(adj)} atoms, {bonds} bonds, as SCOPE perceived them from the geometry (covalent radii). This is the connectivity SCOPE uses to find molecules, ligands and fragments."
                      if adj else "SCOPE could not build a connectivity matrix for this source."); info.setWordWrap(True)
        close = QPushButton("Close"); close.clicked.connect(self.accept)
        lay = QVBoxLayout(self); lay.addWidget(info); lay.addWidget(self.table, 1); r = QHBoxLayout(); r.addStretch(1); r.addWidget(close); lay.addLayout(r)

class SourcePanel(QGroupBox):
    """Charge and spin of the selected source: the totals SCOPE will use, where they come from, and buttons to change them."""
    def __init__(self, tab: "SystemsTab", on_saved=None):
        super().__init__(); self.setAccessibleName("Charge and Spin"); self.tab, self.system, self.source, self.info, self.on_saved = tab, "", None, None, on_saved
        self.head = QLabel("Select a source in the tree to see and set its charge and spin."); self.head.setWordWrap(True)
        self.charge, self.spin = QSpinBox(), QSpinBox(); self.charge.setRange(-30, 30); self.spin.setRange(0, 30)
        for box in (self.charge, self.spin): box.setMinimumWidth(90); box.setMinimumHeight(28)
        self.charge.setToolTip("Total charge of the source: the sum of its atoms' charges. Every state of the source uses it.")
        self.spin.setToolTip("Total spin as SCOPE stores it: 2S, the number of unpaired electrons (alpha minus beta). Multiplicity = 2S + 1.")
        self.mult = QLabel(); self.origin = QLabel(); self.origin.setWordWrap(True); self.parity = QLabel(); self.parity.setWordWrap(True)
        self.save_btn, self.confirm_btn = QPushButton("Save totals"), QPushButton("Confirm as they are")
        self.atoms_btn, self.adj_btn = QPushButton("Atoms…"), QPushButton("Connectivity…")
        self.save_btn.setProperty("primary", True)
        self.save_btn.setToolTip("Every atom is set to 0, then the whole charge and spin go on one atom (the first metal, else the first atom). Use Atoms… to place them yourself.")
        self.confirm_btn.setToolTip("Marks the current values as checked, without changing them.")
        self.save_btn.clicked.connect(self.save); self.confirm_btn.clicked.connect(self.confirm); self.atoms_btn.clicked.connect(self.open_atoms); self.adj_btn.clicked.connect(self.open_adjacency)
        self.charge.valueChanged.connect(self.check); self.spin.valueChanged.connect(self.check)
        self.where = QLabel(); self.where.setWordWrap(True); self.where.setObjectName("pagesub")
        form = QFormLayout(); form.addRow("Total charge", self.charge); sp = QHBoxLayout(); sp.addWidget(self.spin); sp.addWidget(self.mult, 1); form.addRow("Total spin (2S)", sp)
        b1 = QHBoxLayout(); b1.addWidget(self.save_btn); b1.addWidget(self.confirm_btn); b1.addStretch(1)
        b2 = QHBoxLayout(); b2.addWidget(self.atoms_btn); b2.addWidget(self.adj_btn); b2.addStretch(1)
        lay = QVBoxLayout(self); lay.addWidget(self.head); lay.addLayout(form); lay.addWidget(self.parity); lay.addLayout(b1); lay.addLayout(b2); lay.addWidget(self.origin); lay.addWidget(self.where); lay.addStretch(1)
        self.show_none()

    def show_none(self, text: str="Select a source in the tree to see and set its charge and spin.") -> None:
        self.system, self.source, self.info = "", None, None; self.head.setText(text)
        for w in (self.charge, self.spin, self.save_btn, self.confirm_btn, self.atoms_btn, self.adj_btn): w.setEnabled(False)
        for w in (self.mult, self.origin, self.parity, self.where): w.setText("")
        self.parity.hide()

    def show_source(self, system: str, source: object, info: "systems.SourceInfo") -> None:
        self.system, self.source, self.info = system, source, info
        self.head.setText(f"<b>{info.name}</b> in system <b>{system}</b>: {info.kind or 'source'}, {info.formula}, {info.natoms} atoms, {info.electrons} electrons when neutral")
        for w in (self.charge, self.spin, self.save_btn, self.confirm_btn, self.atoms_btn, self.adj_btn): w.setEnabled(True)
        for w, v in ((self.charge, info.charge or 0), (self.spin, info.spin or 0)): w.blockSignals(True); w.setValue(int(v)); w.blockSignals(False)
        if info.origin == "user": self.origin.setText("Set or confirmed by you."); set_kind(self.origin, "ok")
        else: self.origin.setText(systems.default_note(info.fmt) + " Check these values before running: SCOPE will use them for every calculation of this source."); set_kind(self.origin, "warn")
        self.where.setText(("Used by branches: " + ", ".join(info.branches) + ". " if info.branches else "No branch uses this source yet. ") + systems.CLUSTER_NOTE)
        self.confirm_btn.setVisible(info.origin != "user"); self.check()

    def check(self) -> None:
        q, s = self.charge.value(), self.spin.value(); self.mult.setText(multiplicity_label(s))
        problem = systems.charge_spin_problem(self.info.electrons if self.info else None, q, s)
        self.parity.setText(problem); set_kind(self.parity, "err" if problem else "")
        self.parity.setVisible(bool(problem))
        changed = self.info is not None and (q, s) != (self.info.charge, self.info.spin)
        self.save_btn.setEnabled(self.info is not None and not problem and (changed or self.info.origin != "user"))
        self.confirm_btn.setEnabled(self.info is not None and not changed and self.info.parity_ok is not False)

    def save(self) -> None:
        try: systems.set_charge_spin(self.tab.session.env, self.system, self.info.name, charge=self.charge.value(), spin=self.spin.value(), env_path=self.tab.session.info.filepath)
        except Exception as exc: QMessageBox.warning(self, "Not saved", str(exc)); return
        self.changed()

    def confirm(self) -> None:
        try: systems.confirm_defaults(self.tab.session.env, self.system, self.info.name, env_path=self.tab.session.info.filepath)
        except Exception as exc: QMessageBox.warning(self, "Not saved", str(exc)); return
        self.changed()

    def changed(self) -> None:
        """After a saved change: the tree shows the new values, and the window that holds this panel reads the system again."""
        self.tab.reload_source(self.system, self.info.name)
        if self.on_saved: self.on_saved()

    def open_atoms(self) -> None:
        why = systems.edit_blocked(self.tab.session.info.filepath if self.tab.session.info else "", self.system)
        if why: QMessageBox.information(self, "Not now", why); return
        if AtomsDialog(self, self.tab.session, self.system, self.source).exec(): self.changed()

    def open_adjacency(self) -> None:
        AdjacencyDialog(self, self.source).exec()

class SourceTotalsDialog(QDialog):
    """Edits one or both totals and previews compatibility for every checked source."""
    def __init__(self, parent: QWidget, sources: dict, column: int):
        super().__init__(parent)
        self.sources = sources
        self.setWindowTitle("Charge and spin")
        n = len(sources)
        head = QLabel(f"{n} checked source{'s' if n != 1 else ''}. Leave either field blank to keep its current values."); head.setWordWrap(True)
        self.charge, self.spin = QLineEdit(), QLineEdit()
        self.charge.setValidator(QIntValidator(self.charge))
        self.spin.setValidator(QIntValidator(0, 2147483647, self.spin))
        for field in (self.charge, self.spin):
            field.setPlaceholderText("Keep current")
            field.textChanged.connect(self.check)
        self.mult = QLabel(); self.spin.setMaximumWidth(110)
        spin_label = QLabel("Total &spin (2S)"); spin_label.setBuddy(self.spin)
        spin_row = QHBoxLayout(); spin_row.addWidget(self.spin); spin_row.addWidget(self.mult, 1)
        form = QFormLayout(); form.addRow("&Total charge", self.charge); form.addRow(spin_label, spin_row)
        self.parity = QLabel(); self.parity.setTextFormat(Qt.PlainText); self.parity.setWordWrap(True); set_kind(self.parity, "err")
        self.problems = QScrollArea(); self.problems.setFrameShape(QFrame.NoFrame); self.problems.setWidgetResizable(True)
        self.problems.setMinimumHeight(72); self.problems.setMaximumHeight(120); self.problems.setWidget(self.parity); self.parity.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.save_btn, cancel = QPushButton("Save totals"), QPushButton("Cancel")
        self.save_btn.setProperty("primary", True); self.save_btn.setDefault(True)
        self.save_btn.clicked.connect(self.accept); cancel.clicked.connect(self.reject)
        buttons = QHBoxLayout(); buttons.addStretch(1); buttons.addWidget(cancel); buttons.addWidget(self.save_btn)
        layout = QVBoxLayout(self); layout.addWidget(head); layout.addLayout(form); layout.addWidget(self.problems, 1); layout.addLayout(buttons)
        self.check()
        self.resize(460, self.sizeHint().height())
        (self.charge if column == 1 else self.spin).setFocus()

    def values(self) -> tuple:
        return tuple(field.validator().locale().toInt(field.text())[0] if field.hasAcceptableInput() else None for field in (self.charge, self.spin))

    def check(self) -> None:
        charge, spin = self.values()
        self.mult.setText(multiplicity_label(spin) if spin is not None else "")
        fields = self.charge, self.spin
        entered = any(field.text() for field in fields) and all(not field.text() or field.hasAcceptableInput() for field in fields)
        problems, incompatible = [], []
        if entered:
            for (system, name), (electrons, q, s) in self.sources.items():
                q = q if charge is None else charge
                s = s if spin is None else spin
                problem = systems.charge_spin_problem(None, q, s)
                if problem: problems.append(f"{system} / {name}: {problem}")
                elif systems.spin_parity_ok(electrons, q, s) is False: incompatible.append(f"{system} / {name}")
        self.save_btn.setEnabled(entered and not problems)
        if incompatible:
            problems.extend(["Sources incompatible with that Charge/Spin combination have been detected:", *incompatible])
        self.parity.setText("\n".join(problems))
        self.problems.setVisible(bool(problems))

class AddSourceDialog(QDialog):
    """Adds a source of the chosen format to an existing system and reports invalid files."""
    def __init__(self, tab: "SystemsTab", names: list, current: str):
        super().__init__(tab); self.tab, self.added = tab, ""; self.setWindowTitle("Add Source"); theme.fit(self, 680, 420)
        self.system = QComboBox(); self.system.addItems(names)
        if current in names: self.system.setCurrentText(current)
        self.group = QButtonGroup(self); box = QVBoxLayout()
        for i, (key, label) in enumerate(systems.FORMATS):
            b = QRadioButton(label); b.setProperty("fmt", key); self.group.addButton(b, i); box.addWidget(b)
        self.group.button(0).setChecked(True)
        self.file, self.cif, self.name = QLineEdit(), QLineEdit(), QLineEdit()
        self.file.setPlaceholderText("the file to add (any name)"); self.cif.setPlaceholderText("optional CIF metadata for the same crystal")
        self.name.setPlaceholderText("letters, digits, '_', '-' or '.'")
        browse, browse_cif = QPushButton("Browse…"), QPushButton("Browse…"); self.browse_cif = browse_cif
        browse.clicked.connect(self.pick_file); browse_cif.clicked.connect(self.pick_cif)
        frow, crow = QHBoxLayout(), QHBoxLayout(); frow.addWidget(self.file, 1); frow.addWidget(browse); crow.addWidget(self.cif, 1); crow.addWidget(browse_cif)
        form = QFormLayout(); form.addRow("System", self.system); form.addRow("Format", box); form.addRow("File", frow); form.addRow(".cif (optional)", crow); form.addRow("Source name", self.name)
        self.note = QLabel(); self.note.setWordWrap(True); self.note.setObjectName("pagesub")
        ok, cancel = QPushButton("Add"), QPushButton("Cancel"); ok.setProperty("primary", True); ok.clicked.connect(self.add); cancel.clicked.connect(self.reject)
        row = QHBoxLayout(); row.addStretch(1); row.addWidget(cancel); row.addWidget(ok)
        lay = QVBoxLayout(self); lay.addLayout(form); lay.addWidget(self.note); lay.addStretch(1); lay.addLayout(row)
        self.group.buttonToggled.connect(lambda *_: self.update_format()); self.update_format()

    def fmt(self) -> str:
        return self.group.checkedButton().property("fmt")

    def update_format(self) -> None:
        c2m = self.fmt() == "cell2mol"; self.cif.setEnabled(c2m); self.browse_cif.setEnabled(c2m)
        self.note.setText({"xyz": "A text file: the number of atoms, a comment line, then one 'Element x y z' line per atom. Charge and spin start at 0: check them afterwards.",
                           "cell2mol": "A cell2mol cell (.gmol, a pickled Cell). If you start from a CIF file, run cell2mol first. You can also attach the original CIF as metadata.",
                           "rdkit": "A pickled RDKit Mol with 3D coordinates and explicit hydrogens. The atoms' formal charges and radical electrons become their charge and spin."}[self.fmt()]
                          + "\n\nOnly open files you made or trust: a pickled file can run code when it is read.")

    def pick_file(self) -> None:
        start = os.path.dirname(self.file.text()) or (self.tab.session.info.sources_path if self.tab.session.info else "")
        path, _ = QFileDialog.getOpenFileName(self, "File to add as a source", start, "All files (*)")
        if not path: return
        self.file.setText(path)
        guess = systems.guess_format(path)
        for b in self.group.buttons():
            if b.property("fmt") == guess and not self.group.checkedButton() is b and guess != "xyz": b.setChecked(True)
        if not self.name.text().strip(): self.name.setText(systems.default_name(path).replace("cell_", "", 1) if guess == "cell2mol" else systems.default_name(path))
        if self.fmt() == "cell2mol" and not self.cif.text().strip(): self.cif.setText(systems.matching_cif(path))

    def pick_cif(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "The .cif of this cell", os.path.dirname(self.file.text()), "CIF files (*.cif);;All files (*)")
        if path: self.cif.setText(path)

    def add(self) -> None:
        system, path = self.system.currentText(), self.file.text().strip()
        if not path: QMessageBox.information(self, "No file", "Choose the file to add."); return
        why = systems.edit_blocked(self.tab.session.info.filepath, system)
        if why: QMessageBox.information(self, "Not now", why); return
        try: self.added = systems.add_source(self.tab.session.env, system, self.fmt(), path, self.name.text().strip() or systems.default_name(path),
                                             cif=self.cif.text().strip(), env_path=self.tab.session.info.filepath)
        except Exception as exc: QMessageBox.warning(self, "Not added", str(exc)); return
        self.accept()

class ItemDialog(QDialog):
    """What a double-click on the tree opens, like the Pipeline's editors: SCOPE's own description of the system, source or state
    (its __repr__), its structure, and for a source or a state the charge and spin with the buttons that change them."""
    def __init__(self, tab: "SystemsTab", data: tuple):
        super().__init__(tab); self.tab, self.data = tab, tuple(data); self.setAttribute(Qt.WA_DeleteOnClose)
        kind = self.data[0]; name = " · ".join(str(x) for x in self.data[1:])
        self.setWindowTitle(f"{kind.capitalize()} {name}"); theme.fit(self, 1180, 780)
        from PySide6.QtGui import QFontDatabase
        from scope.gui.structure_view import StructurePanel
        system = escape(str(self.data[1]))
        identity = f"System <b>{system}</b>" if kind == "system" else f"Source <b>{escape(str(self.data[2]))}</b> of System <b>{system}</b>"
        self.identity = QLabel(identity); self.identity.setWordWrap(True)
        self.text = QPlainTextEdit(); self.text.setReadOnly(True); self.text.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont)); self.text.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.structure = StructurePanel(three_d_only=True)
        self.panel = SourcePanel(tab, on_saved=self.reload) if kind in ("source", "state") else None
        description = QLabel("SCOPE's description"); description.setObjectName("detailtitle")
        description_box = QWidget(); desc = QVBoxLayout(description_box); desc.setContentsMargins(0, 0, 0, 0); desc.addWidget(description); desc.addWidget(self.text, 1)
        grid = QGridLayout(); grid.setHorizontalSpacing(18); grid.setVerticalSpacing(14)
        grid.setColumnStretch(0, 2); grid.setColumnStretch(1, 3); grid.setRowStretch(0, 3); grid.setRowStretch(1, 2)
        grid.addWidget(description_box, 0, 0); grid.addWidget(self.structure, 0, 1); grid.addWidget(QWidget(), 1, 1)
        if self.panel:
            charge_spin = QLabel("Charge and Spin"); charge_spin.setObjectName("detailtitle")
            self.controls_scroll = QScrollArea(); self.controls_scroll.setWidgetResizable(True); self.controls_scroll.setFrameShape(QFrame.NoFrame); self.controls_scroll.setWidget(self.panel)
            source_box = QWidget(); controls = QVBoxLayout(source_box); controls.setContentsMargins(0, 0, 0, 0); controls.addWidget(charge_spin); controls.addWidget(self.controls_scroll, 1)
            grid.addWidget(source_box, 1, 0)
        close = QPushButton("Close"); close.clicked.connect(self.accept)
        row = QHBoxLayout(); row.addWidget(self.identity, 1); row.addWidget(close)
        lay = QVBoxLayout(self); lay.addLayout(grid, 1); lay.addLayout(row)
        self.reload()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self.panel: self.fit_controls()

    def fit_controls(self) -> None:
        """Keeps the source controls wide enough for their themed widgets and scrollbar."""
        self.controls_scroll.setMinimumWidth(self.panel.minimumSizeHint().width() + self.controls_scroll.verticalScrollBar().sizeHint().width())

    def reload(self) -> None:
        """Reads the system again (after a change) and shows the item."""
        from scope.gui import structure
        kind, system = self.data[0], self.data[1]; r = self.tab.row(system)
        obj = self.tab.loaded(r.file) if r and r.file else None
        if obj is None:
            self.text.setPlainText("No system file in this folder." if r and not r.file else "The system file cannot be read.")
            found = structure.structures_for(r, self.tab.session.info.sources_path if self.tab.session.info else "") if r else []
            if found: self.structure.set_structures(found)
            else: self.structure.clear("No structure could be read for this system.")
            if self.panel: self.panel.show_none("")
            return
        target, title = obj, None
        try:
            if kind != "system":
                src = systems.find_source(obj, self.data[2]); target = src
                if kind == "state":
                    target = next((st for st in getattr(src, "states", []) or [] if str(st.name) == self.data[3]), src); title = f"{src.name} · {self.data[3]}"
        except KeyError:
            self.text.setPlainText(f"'{self.data[2]}' is no longer in system '{system}'.")
            self.structure.clear("No structure could be read for this source."); self.panel.show_none(""); return
        try: description = repr(target)
        except Exception as exc: description = f"(SCOPE could not describe it: {type(exc).__name__}: {exc})"
        self.text.setPlainText(description)
        found = structure.structures_from(obj)
        if found: self.structure.set_structures(found)
        else: self.structure.clear("No structure could be read for this system.")
        if kind == "system": return
        info = systems.source_info(src); self.panel.show_source(system, src, info)
        if self.isVisible(): self.fit_controls()
        for i in range(self.structure.chooser.count()):
            text = self.structure.chooser.itemText(i)
            if (title and text == title) or (not title and (text == src.name or text.startswith(f"{src.name} · "))): self.structure.chooser.setCurrentIndex(i); break

class SystemsTab(QWidget):
    """Shows systems and sources, with controls to import and manage the local selection."""
    COLUMNS = ["System / Source", "Charge", "Spin (2S)", "Formula · used by"]
    IMPORT_LABELS = {"xyz": ("XYZ", "XYZ files (*.xyz)"), "cell2mol": ("cell2mol cell", "cell2mol files (*.gmol *.cell)"), "rdkit": ("RDKit molecule", "Saved RDKit molecules (*.pkl *.pickle *.mol)")}

    def __init__(self, session):
        super().__init__()
        self.session, self.rows, self.cache, self.dialog = session, [], {}, None    ## cache: system file -> (fingerprint, loaded System)
        self.task = None
        self.tree = SystemsTree(); self.header = SystemsHeader(self.COLUMNS, self.tree); self.tree.setHeader(self.header)
        self.tree.setColumnCount(len(self.COLUMNS)); self.tree.setHeaderLabels(self.COLUMNS)
        self.header.setSectionResizeMode(0, QHeaderView.ResizeToContents); self.header.setStretchLastSection(True)
        for col, button in self.header.buttons.items(): button.clicked.connect(lambda checked=False, column=col: self.edit_totals(column))
        for col in (1, 2): self.tree.headerItem().setTextAlignment(col, Qt.AlignCenter)
        self.tree.setExpandsOnDoubleClick(False); self.tree.setAlternatingRowColors(True)
        self.tree.itemExpanded.connect(self.expand); self.tree.itemDoubleClicked.connect(lambda item, _col: self.open_item(item))
        self.tree.groupToggled.connect(self.toggle_group); self.tree.checksChanged.connect(self.update_actions); self.tree.itemChanged.connect(lambda *_: self.update_actions())
        self.systems_btn, self.sources_btn, self.refresh_btn = QPushButton("Systems"), QPushButton("Sources"), QPushButton("Refresh")
        self.archive_btn, self.remove_btn = QPushButton("Archive…"), QPushButton("Remove")
        self.archive_btn.setToolTip("Move checked systems and their local files into the project’s Archive folder.")
        self.remove_btn.setToolTip("Move checked systems to the project’s Trash folder and remove checked sources from their systems.")
        self.refresh_btn.clicked.connect(session.systemsChanged.emit)
        self.archive_btn.clicked.connect(lambda: self.manage_selection(archive=True))
        self.remove_btn.clicked.connect(lambda: self.manage_selection(archive=False))
        smenu, fmenu = QMenu(self.systems_btn), QMenu(self.sources_btn)
        smenu.addAction("Create…", self.create_system); smenu.addAction("Import saved system…", self.import_system)
        for fmt, (label, _) in self.IMPORT_LABELS.items(): fmenu.addAction(f"Import {label}…", lambda checked=False, key=fmt: self.import_sources(key))
        fmenu.addSeparator(); self.add_action = fmenu.addAction("Add to checked system…", self.add_source)
        self.systems_btn.setMenu(smenu); self.sources_btn.setMenu(fmenu)
        self.system_info_btn = self.info_button("What is a system?", "A SCOPE record that holds related sources, calculations and results.")
        self.source_info_btn = self.info_button("What is a source?", "A molecule or crystal structure within a system, such as a low-spin geometry.")
        self.menu_group, self.operations = QWidget(), QWidget()
        menus = QHBoxLayout(self.menu_group); menus.setContentsMargins(0, 0, 0, 0); menus.setSpacing(2)
        menus.addWidget(self.systems_btn); menus.addWidget(self.system_info_btn); menus.addSpacing(10); menus.addWidget(self.sources_btn); menus.addWidget(self.source_info_btn)
        actions = QHBoxLayout(self.operations); actions.setContentsMargins(0, 0, 0, 0)
        for button in (self.refresh_btn, self.archive_btn, self.remove_btn): actions.addWidget(button)
        toolbar = QWidget(); toolbar.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.toolbar_layout = QBoxLayout(QBoxLayout.LeftToRight, toolbar); self.toolbar_layout.setContentsMargins(0, 0, 0, 0); self.toolbar_layout.setSpacing(8)
        self.toolbar_layout.addWidget(self.menu_group, 1, Qt.AlignLeft)
        self.toolbar_layout.addWidget(self.operations, 0, Qt.AlignRight)
        view = QHBoxLayout(); self.expand_btn, self.collapse_btn = QPushButton("Expand all"), QPushButton("Collapse all")
        self.expand_btn.clicked.connect(self.expand_all); self.collapse_btn.clicked.connect(self.tree.collapseAll)
        view.addWidget(self.expand_btn); view.addWidget(self.collapse_btn); view.addStretch(1)
        line = QFrame(); line.setFrameShape(QFrame.HLine)
        lay = QVBoxLayout(self); lay.addWidget(toolbar); lay.addWidget(line); lay.addLayout(view); lay.addWidget(self.tree, 1)
        session.systemsChanged.connect(self.refresh)
        self.update_actions()

    def info_button(self, label: str, message: str) -> QToolButton:
        button = QToolButton(self); button.setText("ⓘ"); button.setToolTip(message); button.setAccessibleName(label)
        button.setAutoRaise(True); button.setFixedWidth(20)
        button.setStyleSheet("QToolButton { background: transparent; border: 0; padding: 1px; }")
        button.clicked.connect(lambda: QToolTip.showText(button.mapToGlobal(button.rect().bottomLeft()), message, button))
        return button

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        minimum = self.menu_group.sizeHint().width() + self.operations.sizeHint().width() + 40
        wide = self.layout().contentsRect().width() >= minimum
        self.toolbar_layout.setDirection(QBoxLayout.LeftToRight if wide else QBoxLayout.TopToBottom)
        self.toolbar_layout.setAlignment(self.operations, Qt.AlignRight if wide else Qt.AlignLeft)

    ##### tree #####
    def loaded(self, file: str) -> "object | None":
        """The System of a file, read once and again only when the file changes (it is a pickle: only files the user trusts are read)."""
        from scope.gui.results import fingerprint, load_quietly
        fp = fingerprint(file)
        if file not in self.cache or self.cache[file][0] != fp:
            try: obj, _ = load_quietly(file)
            except Exception: obj = None
            self.cache[file] = (fp, obj if getattr(obj, "object_type", None) == "system" else None)
        return self.cache[file][1]

    def refresh(self) -> None:
        self.rows = self.session.systems(); self.tree.checkbox_press = None
        with QSignalBlocker(self.tree):
            self.tree.clear()
            bold = QFont(self.tree.font()); bold.setBold(True)
            for r in self.rows:
                done = (("finished: " + ", ".join(r.finished)) if r.finished else "") + (("  terminated: " + ", ".join(r.terminated)) if r.terminated else "")
                it = QTreeWidgetItem(self.tree, [r.name, "", "", done if r.file else "no system file"]); it.setData(0, ROLE, ("system", r.name)); it.setFont(0, bold)
                it.setData(3, ROLE, done)
                it.setToolTip(0, "Double-click the name to see the system. Double-click the checkbox to select or clear all systems.")
                it.setCheckState(0, Qt.Unchecked)
                if r.file: QTreeWidgetItem(it, ["…"])                        ## filled when expanded
        if self.rows: self.tree.setCurrentItem(self.tree.topLevelItem(0)); self.tree.topLevelItem(0).setExpanded(True)
        self.update_actions()

    def row(self, name: str):
        return next((r for r in self.rows if r.name == name), None)

    def expand(self, item: QTreeWidgetItem) -> None:
        data = item.data(0, ROLE)
        if not data or data[0] != "system" or item.data(0, POPULATED) or not item.childCount(): return
        item.takeChildren(); r = self.row(data[1]); obj = self.loaded(r.file) if r and r.file else None
        item.setData(0, POPULATED, True)
        if obj is None: QTreeWidgetItem(item, ["(the system file cannot be read)"]); return
        tree = systems.tree_from(obj)
        status = item.data(3, ROLE)
        with QSignalBlocker(self.tree):
            item.setText(3, (status + "   " if status else "") + (f"{len(tree.sources)} source(s), branches: {', '.join(tree.branches) or 'none'}" if tree.sources else "No sources"))
            for s in tree.sources: self.add_source_item(item, data[1], s)

    def expand_all(self) -> None:
        for i in range(self.tree.topLevelItemCount()): self.expand(self.tree.topLevelItem(i))
        self.tree.expandAll()

    def add_source_item(self, parent: QTreeWidgetItem, system: str, s: "systems.SourceInfo") -> QTreeWidgetItem:
        c = theme.colors()
        number = lambda v: "?" if v is None else (f"{v:+d}" if v else "0")
        it = QTreeWidgetItem(parent, [s.name, number(s.charge), "?" if s.spin is None else str(s.spin), f"{s.formula} · " + (", ".join(s.branches) or "no branch yet")])
        incompatible = s.parity_ok is False
        it.setData(0, ROLE, ("source", system, s.name)); it.setForeground(0, QBrush(QColor(c["err" if incompatible else "accent"])))
        it.setToolTip(0, f"A source ({s.kind or 'source'}, {s.natoms} atoms, from {systems.FORMAT_LABELS.get(s.fmt, s.fmt)}). Double-click the name for details or the checkbox to select or clear all sources in this system.")
        it.setCheckState(0, Qt.Unchecked)
        for col in (1, 2): it.setTextAlignment(col, Qt.AlignCenter)
        if incompatible:
            tip = systems.charge_spin_problem(s.electrons, s.charge, s.spin); colour = c["err"]
            it.setToolTip(0, f"{tip}\n{it.toolTip(0)}")
        elif s.origin != "user":
            tip = "Not confirmed yet. " + systems.default_note(s.fmt) + " Double-click to check them."; colour = c["warn"]
        else: tip, colour = "Totals of the source (sums of its atoms' values), set or confirmed by you. Every state uses them.", None
        for col in (1, 2):
            it.setToolTip(col, tip)
            if colour: it.setForeground(col, QBrush(QColor(colour)))
        return it

    def reload_source(self, system: str, source: str) -> None:
        """After a change: reads the system again and redraws its branch of the tree, keeping the source selected."""
        self.session.forget_systems()
        top = next((self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount()) if self.tree.topLevelItem(i).data(0, ROLE) == ("system", system)), None)
        if top is None: self.refresh(); return
        top.takeChildren(); top.setData(0, POPULATED, False); QTreeWidgetItem(top, ["…"]); top.setExpanded(False); top.setExpanded(True); self.expand(top)
        for i in range(top.childCount()):
            if top.child(i).data(0, ROLE) == ("source", system, source): self.tree.setCurrentItem(top.child(i)); break
        self.update_actions()

    def toggle_group(self, item: QTreeWidgetItem, was_checked: bool) -> None:
        choices = self.tree.checkable_siblings(item)
        checked = all(was_checked if row is item else row.checkState(0) == Qt.Checked for row in choices)
        with QSignalBlocker(self.tree):
            for row in choices: row.setCheckState(0, Qt.Unchecked if checked else Qt.Checked)
        self.update_actions()

    def checked_items(self) -> tuple:
        selected, sources = [], {}
        for i in range(self.tree.topLevelItemCount()):
            row = self.tree.topLevelItem(i); name = row.data(0, ROLE)[1]
            if row.checkState(0) == Qt.Checked: selected.append(name)
            for j in range(row.childCount()):
                child = row.child(j)
                if child.checkState(0) == Qt.Checked: sources.setdefault(name, []).append(child.data(0, ROLE)[2])
        return selected, sources

    def update_actions(self) -> None:
        selected, sources = self.checked_items()
        self.systems_btn.setEnabled(self.task is None); self.sources_btn.setEnabled(self.task is None)
        self.archive_btn.setEnabled(self.task is None and bool(selected)); self.remove_btn.setEnabled(self.task is None and bool(selected or sources))
        for button in self.header.buttons.values(): button.setEnabled(self.task is None and bool(sources))
        row = self.row(selected[0]) if len(selected) == 1 else None
        self.add_action.setEnabled(bool(row and row.file))

    def restore_checks(self, selected: list, sources: dict) -> None:
        with QSignalBlocker(self.tree):
            for i in range(self.tree.topLevelItemCount()):
                row = self.tree.topLevelItem(i); name = row.data(0, ROLE)[1]
                if name in selected: row.setCheckState(0, Qt.Checked)
                if name not in sources: continue
                self.expand(row); row.setExpanded(True)
                for j in range(row.childCount()):
                    child = row.child(j)
                    if child.text(0) in sources[name]: child.setCheckState(0, Qt.Checked)
        self.update_actions()

    def edit_totals(self, column: int) -> None:
        _, sources = self.checked_items()
        if self.task is not None or not sources or not self.need_environment(): return
        env, path = self.session.env, self.session.info.filepath
        previous = {}
        try:
            for system, names in sources.items():
                row = self.row(system); obj = self.loaded(row.file) if row and row.file else None
                if obj is None: raise ValueError(f"The system file for '{system}' could not be opened.")
                for name in names:
                    src = systems.find_source(obj, name)
                    if not systems.atoms_of(src): raise ValueError(f"{system} / {name} has no atoms.")
                    previous[system, name] = (systems.electrons_of(src), *systems.totals(src))
        except (KeyError, ValueError) as exc: QMessageBox.warning(self, "Could not open source totals", str(exc)); return
        dialog = SourceTotalsDialog(self, previous, column)
        if not dialog.exec() or env is not self.session.env: return
        charge, spin = dialog.values()

        def save() -> tuple:
            systems.set_source_totals(env, sources, charge, spin, env_path=path)
            return "", ""

        self.run_change("Saving the totals of the checked sources…", save, keep_checks=True)

    def open_item(self, item: QTreeWidgetItem) -> "ItemDialog | None":
        """Double-click: the item's window (window-modal, so the page stays as it is behind it)."""
        data = item.data(0, ROLE) if item else None
        if not data: return None
        self.dialog = ItemDialog(self, data); self.dialog.open()
        return self.dialog

    def selected_system(self) -> str:
        items = self.tree.selectedItems(); data = items[0].data(0, ROLE) if items else None
        return data[1] if data else ""

    def select_system(self, name: str) -> None:
        for i in range(self.tree.topLevelItemCount()):
            if self.tree.topLevelItem(i).text(0) == name: self.tree.setCurrentItem(self.tree.topLevelItem(i)); return

    ##### create and add #####
    def need_environment(self) -> bool:
        if self.session.env: return True
        QMessageBox.information(self, "No environment", "Create or open an environment first."); return False

    def create_system(self) -> None:
        """Creates an empty system with the chosen name."""
        if not self.need_environment(): return
        name, ok = QInputDialog.getText(self, "Create System", "Name of the new system (letters, digits, '_', '-' or '.'):")
        if not ok or not name.strip(): return
        try: systems.create_system(self.session.env, name.strip())
        except Exception as exc: QMessageBox.warning(self, "System not created", str(exc)); return
        self.session.systemsChanged.emit(); self.select_system(name.strip())

    def add_source(self) -> None:
        """Add Source: a file of the chosen format becomes a new source of the selected system."""
        if not self.need_environment(): return
        names = [r.name for r in self.rows if r.file]
        if not names: QMessageBox.information(self, "No system yet", "Create a system first: Create System…"); return
        checked, _ = self.checked_items()
        dialog = AddSourceDialog(self, names, checked[0] if len(checked) == 1 else self.selected_system())
        if not dialog.exec() or not dialog.added: return
        system = dialog.system.currentText(); self.session.systemsChanged.emit(); self.reload_source(system, dialog.added)
        QMessageBox.information(self, "Source added", f"Added '{dialog.added}' to '{system}'.\n\nCheck its charge and spin: double-click it in the tree.\n\n{systems.CLUSTER_NOTE}")

    def import_sources(self, fmt: str) -> None:
        if not self.need_environment(): return
        label, filters = self.IMPORT_LABELS[fmt]
        caption = f"Select one or more {label} files"
        if fmt == "cell2mol": caption += " (convert CIF files with cell2mol first)"
        paths, _ = QFileDialog.getOpenFileNames(self, caption, self.session.info.sources_path, filters + ";;All files (*)")
        if not paths: return
        names = [r.name for r in self.rows if r.file]
        modes = ["One new system per file", "One new system for all files"]
        if names: modes.append("Add to an existing system")
        mode = modes[0]
        if len(paths) > 1:
            mode, ok = QInputDialog.getItem(self, "Import sources", f"Where should the {len(paths)} sources go?", modes, editable=False)
            if not ok: return
        target = ""
        if mode == modes[1]:
            target, ok = QInputDialog.getText(self, "New system", "Name of the new system:")
            if not ok or not target.strip(): return
            target = target.strip()
        elif mode != modes[0]:
            current = self.selected_system()
            target, ok = QInputDialog.getItem(self, "Add sources", "System:", names, names.index(current) if current in names else 0, False)
            if not ok: return
        files = [(p, systems.default_name(p), fmt, "") for p in paths]
        env, info = self.session.env, self.session.info

        def copy_sources() -> tuple:
            if mode == modes[1]:
                systems.create_system(env, target, files)
                return target, ""
            failed, selected = [], ""
            for path, name, key, cif in files:
                try:
                    if mode == modes[0]: systems.create_system(env, name, [(path, name, key, cif)]); selected = name
                    else: systems.add_source(env, target, key, path, name, cif, env_path=info.filepath); selected = target
                except Exception as exc: failed.append(f"{os.path.basename(path)}: {exc}")
            return selected, "\n".join(failed)

        self.run_change("Importing sources…", copy_sources)

    def import_system(self) -> None:
        if not self.need_environment(): return
        from scope.gui.results import load_quietly

        path, _ = QFileDialog.getOpenFileName(self, "Import a saved SCOPE system", self.session.info.systems_path, "SCOPE systems (*.npy);;All files (*)")
        if not path: return
        if QMessageBox.question(self, "Import saved system", "Only import a SCOPE system file you created or trust. Copy this system into the current project?") != QMessageBox.Yes: return
        try:
            system, _ = load_quietly(path)
            if getattr(system, "object_type", "") != "system": raise ValueError("This file is not a saved SCOPE System.")
        except Exception as exc: QMessageBox.warning(self, "System could not be opened", str(exc)); return
        computations = systems.import_folder(path, system, "Computations", "computations_path")
        if system.branches and not os.path.isdir(computations):
            computations = QFileDialog.getExistingDirectory(self, f"Choose the computations folder for {system.name}", os.path.dirname(path))
            if not computations: return
        env = self.session.env
        self.run_change("Copying the saved system and computations…", lambda: (systems.import_system(env, path, system, computations), ""))

    def manage_selection(self, archive: bool) -> None:
        selected, sources = self.checked_items()
        sources = {} if archive else {name: entries for name, entries in sources.items() if name not in selected}
        if not (selected or sources) or not self.need_environment(): return
        title = "Archive selected systems" if archive else "Remove selected items"
        destination = "Archive" if archive else "Trash"
        items = [f"System: {name} → {destination}" for name in selected]
        items.extend(f"Source: {system} / {name}" for system, names in sources.items() for name in names)
        note = f"Local system folders and their files will be moved into the project’s {destination}." if selected else ""
        if sources: note += ("\n" if note else "") + "Sources are removed from their system. Their files and computation history are kept."
        if QMessageBox.question(self, title, "\n".join(items) + "\n\n" + note) != QMessageBox.Yes: return
        env, info = self.session.env, self.session.info

        def change_selection() -> tuple:
            failures, moved = [], []
            for name in selected:
                try: moved.append(systems.retire_system(info, name, archive))
                except Exception as exc: failures.append(f"{name}: {exc}")
            for name, entries in sources.items():
                try: systems.remove_sources(env, name, entries, env_path=info.filepath)
                except Exception as exc: failures.append(f"{name}: {exc}")
            return "", "\n".join(failures), os.path.dirname(moved[0]) if moved else ""

        self.run_change("Updating the selected systems and sources…", change_selection)

    def run_change(self, message: str, operation, keep_checks: bool=False) -> None:
        """Runs local file operations in the background and refreshes the tree when they finish."""
        if self.task is not None: return
        env = self.session.env
        def finished(result):
            selected, warning, *folder = result
            checks = self.checked_items() if keep_checks and env is self.session.env else None
            self.task = None
            self.session.systemsChanged.emit()
            if env is self.session.env and selected: self.select_system(selected)
            if checks: self.restore_checks(*checks)
            self.session.message.emit(f"Moved local system files to {folder[0]}" if folder and folder[0] else "Systems refreshed.")
            if warning: QMessageBox.warning(self, "Some changes could not be made", warning)
        self.task = Task(operation)
        self.task.signals.done.connect(finished); self.task.signals.failed.connect(lambda error: finished(("", error)))
        self.update_actions(); self.session.message.emit(message)
        QThreadPool.globalInstance().start(self.task)
