"""Systems page: the System → Source → State tree, Create System and Add Source (XYZ, cell2mol cell with its .cif, RDKit molecule), and a
window per item (double-click) with SCOPE's description, the structure and the charge and spin of a source (totals, per atom,
connectivity). The logic is in scope.gui.systems; this module only shows it."""
import os
from PySide6.QtCore    import Qt
from PySide6.QtGui     import QBrush, QColor, QFont
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QComboBox, QDialog, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QHeaderView, QInputDialog, QLabel,
                               QLineEdit, QMenu, QMessageBox, QPlainTextEdit, QPushButton, QRadioButton, QSpinBox, QSplitter, QTableWidget, QTableWidgetItem,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)
from scope.gui import backend, systems, theme
from scope.gui.theme import set_kind

ROLE = Qt.UserRole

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
        super().__init__("Charge and spin"); self.tab, self.system, self.source, self.info, self.on_saved = tab, "", None, None, on_saved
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
        lay = QVBoxLayout(self); lay.addWidget(self.head); lay.addLayout(form); lay.addWidget(self.origin); lay.addWidget(self.parity); lay.addLayout(b1); lay.addLayout(b2); lay.addWidget(self.where); lay.addStretch(1)
        self.show_none()

    def show_none(self, text: str="Select a source in the tree to see and set its charge and spin.") -> None:
        self.system, self.source, self.info = "", None, None; self.head.setText(text)
        for w in (self.charge, self.spin, self.save_btn, self.confirm_btn, self.atoms_btn, self.adj_btn): w.setEnabled(False)
        for w in (self.mult, self.origin, self.parity, self.where): w.setText("")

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
        q, s = self.charge.value(), self.spin.value(); self.mult.setText(f"multiplicity {s + 1} ({systems.multiplicity_word(s + 1)})")
        ok = systems.spin_parity_ok(self.info.electrons if self.info else None, q, s)
        if ok is False:
            self.parity.setText(f"{self.info.electrons - q} electrons cannot have 2S = {s}: use 2S = {systems.lowest_spin(self.info.electrons, q)}, {systems.lowest_spin(self.info.electrons, q) + 2}, …"); set_kind(self.parity, "err")
        else: self.parity.setText(""); set_kind(self.parity, "")
        changed = self.info is not None and (q, s) != (self.info.charge, self.info.spin)
        self.save_btn.setEnabled(self.info is not None and ok is not False and (changed or self.info.origin != "user"))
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

class AddSourceDialog(QDialog):
    """Add Source: a file added to a system as a new Source, in the format the user says (XYZ, a cell2mol cell with its .cif, or an RDKit
    molecule). Any file name is accepted: the format is the user's choice, and the file is checked by reading it. The dialog stays open
    when the file cannot be added, with the reason."""
    def __init__(self, tab: "SystemsTab", names: list, current: str):
        super().__init__(tab); self.tab, self.added = tab, ""; self.setWindowTitle("Add Source"); theme.fit(self, 680, 420)
        self.system = QComboBox(); self.system.addItems(names)
        if current in names: self.system.setCurrentText(current)
        self.group = QButtonGroup(self); box = QVBoxLayout()
        for i, (key, label) in enumerate(systems.FORMATS):
            b = QRadioButton(label); b.setProperty("fmt", key); self.group.addButton(b, i); box.addWidget(b)
        self.group.button(0).setChecked(True)
        self.file, self.cif, self.name = QLineEdit(), QLineEdit(), QLineEdit()
        self.file.setPlaceholderText("the file to add (any name)"); self.cif.setPlaceholderText("the .cif of the same crystal (scope_sco needs both)")
        self.name.setPlaceholderText("letters, digits, '_', '-' or '.'")
        browse, browse_cif = QPushButton("Browse…"), QPushButton("Browse…"); self.browse_cif = browse_cif
        browse.clicked.connect(self.pick_file); browse_cif.clicked.connect(self.pick_cif)
        frow, crow = QHBoxLayout(), QHBoxLayout(); frow.addWidget(self.file, 1); frow.addWidget(browse); crow.addWidget(self.cif, 1); crow.addWidget(browse_cif)
        form = QFormLayout(); form.addRow("System", self.system); form.addRow("Format", box); form.addRow("File", frow); form.addRow(".cif", crow); form.addRow("Source name", self.name)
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
                           "cell2mol": "A cell2mol cell (.gmol, a pickled Cell) and its .cif: both are copied to the system's Sources folder, in a folder of their own, as scope_sco reads them.",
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
        self.head = QLabel(); self.head.setWordWrap(True)
        self.text = QPlainTextEdit(); self.text.setReadOnly(True); self.text.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont)); self.text.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.structure = StructurePanel()
        self.panel = SourcePanel(tab, on_saved=self.reload) if kind in ("source", "state") else None
        left = QWidget(); ll = QVBoxLayout(left); ll.setContentsMargins(0, 0, 0, 0); ll.addWidget(QLabel("SCOPE's description")); ll.addWidget(self.text, 1)
        if self.panel: ll.addWidget(self.panel)
        split = QSplitter(Qt.Horizontal); split.addWidget(left); split.addWidget(self.structure); split.setStretchFactor(0, 1); split.setStretchFactor(1, 1); split.setSizes([560, 560])
        close = QPushButton("Close"); close.clicked.connect(self.accept)
        row = QHBoxLayout(); row.addStretch(1); row.addWidget(close)
        lay = QVBoxLayout(self); lay.addWidget(self.head); lay.addWidget(split, 1); lay.addLayout(row)
        self.reload()

    def reload(self) -> None:
        """Reads the system again (after a change) and shows the item."""
        from scope.gui import structure
        kind, system = self.data[0], self.data[1]; r = self.tab.row(system)
        obj = self.tab.loaded(r.file) if r and r.file else None
        if obj is None:
            self.head.setText(f"System <b>{system}</b>: " + ("no system file in this folder." if r and not r.file else "the system file cannot be read."))
            found = structure.structures_for(r, self.tab.session.info.sources_path if self.tab.session.info else "") if r else []
            if found: self.structure.set_structures(found, "", system)
            else: self.structure.clear("No structure could be read for this system.")
            if self.panel: self.panel.show_none("")
            return
        target, title = obj, None
        try:
            if kind != "system":
                src = systems.find_source(obj, self.data[2]); target = src
                if kind == "state":
                    target = next((st for st in getattr(src, "states", []) or [] if str(st.name) == self.data[3]), src); title = f"{src.name} · {self.data[3]}"
        except KeyError: self.head.setText(f"'{self.data[2]}' is no longer in system <b>{system}</b>."); return
        try: description = repr(target)
        except Exception as exc: description = f"(SCOPE could not describe it: {type(exc).__name__}: {exc})"
        self.text.setPlainText(description)
        found = structure.structures_from(obj)
        if found: self.structure.set_structures(found, description, system)
        else: self.structure.clear("No structure could be read for this system.", description)
        if kind == "system":
            tree = systems.tree_from(obj)
            self.head.setText(f"System <b>{system}</b>: {len(tree.sources)} source(s), branches: {', '.join(tree.branches) or 'none'}. Double-click a source in the tree to set its charge and spin.")
            return
        info = systems.source_info(src); self.panel.show_source(system, src, info)
        self.head.setText(f"Source <b>{info.name}</b> of system <b>{system}</b>" + (f", state <b>{self.data[3]}</b>" if kind == "state" else "")
                          + f": {info.kind or 'source'} {info.formula}, {info.natoms} atoms, from {systems.FORMAT_LABELS.get(info.fmt, info.fmt)}.")
        for i in range(self.structure.chooser.count()):
            text = self.structure.chooser.itemText(i)
            if (title and text == title) or (not title and (text == src.name or text.startswith(f"{src.name} · "))): self.structure.chooser.setCurrentIndex(i); break

class SystemsTab(QWidget):
    """The systems of the environment as a tree that fills the page: System (bold) → Source (blue) → State (green), with each source's
    total charge and spin. Create System makes an empty system, Add Source adds a file to the selected one; a double-click opens the
    item (SCOPE's description, its structure, charge and spin)."""
    COLUMNS = ["System / Source / State", "Charge", "Spin (2S)", "Formula · used by / holds"]

    def __init__(self, session):
        super().__init__()
        self.session, self.rows, self.cache, self.dialog = session, [], {}, None    ## cache: system file -> (fingerprint, loaded System)
        self.tree = QTreeWidget(); self.tree.setColumnCount(len(self.COLUMNS)); self.tree.setHeaderLabels(self.COLUMNS)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeToContents); self.tree.header().setStretchLastSection(True)
        for col in (1, 2): self.tree.headerItem().setTextAlignment(col, Qt.AlignCenter)
        self.tree.setExpandsOnDoubleClick(False); self.tree.setAlternatingRowColors(True)
        self.tree.itemExpanded.connect(self.expand); self.tree.itemDoubleClicked.connect(lambda item, _col: self.open_item(item))
        self.create_btn, self.add_btn, refresh = QPushButton("Create System…"), QPushButton("Add Source…"), QPushButton("Refresh")
        self.add_btn.setProperty("primary", True)
        self.create_btn.setToolTip("A new, empty system: only its name. Then add its sources with Add Source…")
        self.add_btn.setToolTip("Adds a file to the selected system as a new source: XYZ, a cell2mol cell with its .cif, or an RDKit molecule.")
        self.create_btn.clicked.connect(self.create_system); self.add_btn.clicked.connect(self.add_source); refresh.clicked.connect(session.systemsChanged.emit)
        imp = QPushButton("Import .xyz ▾"); menu = QMenu(self)
        menu.addAction("One new system per file (system = file name)…", self.import_each)
        menu.addAction("One new system with these files as its sources…", self.import_as_one)
        imp.setMenu(menu); self.import_btn = imp
        legend = QLabel("A <b>System</b> is one file of results. It holds <b>Sources</b> (an .xyz, a cell2mol cell or an RDKit molecule: for instance the high- "
                        "and the low-spin geometry of one compound), and each source holds <b>States</b>: 'initial' when imported, then the states that jobs write. "
                        "Charge and Spin (2S) are each source's totals; amber means not confirmed yet. <b>Double-click</b> a line to see it and to set them.")
        legend.setWordWrap(True); legend.setObjectName("pagesub")
        row = QHBoxLayout(); [row.addWidget(w) for w in (self.create_btn, self.add_btn, imp, refresh)]; row.addStretch(1)
        lay = QVBoxLayout(self); lay.addLayout(row); lay.addWidget(legend); lay.addWidget(self.tree, 1)
        session.systemsChanged.connect(self.refresh)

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
        self.rows = self.session.systems(); self.tree.clear()
        bold = QFont(self.tree.font()); bold.setBold(True)
        for r in self.rows:
            done = (("finished: " + ", ".join(r.finished)) if r.finished else "") + (("  terminated: " + ", ".join(r.terminated)) if r.terminated else "")
            it = QTreeWidgetItem(self.tree, [r.name, "", "", done if r.file else "no system file"]); it.setData(0, ROLE, ("system", r.name)); it.setFont(0, bold)
            it.setToolTip(0, "A system: double-click to see SCOPE's description and its structures.")
            if r.file: QTreeWidgetItem(it, ["…"])                              ## filled when expanded
        if self.rows: self.tree.setCurrentItem(self.tree.topLevelItem(0)); self.tree.topLevelItem(0).setExpanded(True)

    def row(self, name: str):
        return next((r for r in self.rows if r.name == name), None)

    def expand(self, item: QTreeWidgetItem) -> None:
        data = item.data(0, ROLE)
        if not data or data[0] != "system" or (item.childCount() and item.child(0).data(0, ROLE)): return
        item.takeChildren(); r = self.row(data[1]); obj = self.loaded(r.file) if r and r.file else None
        if obj is None: QTreeWidgetItem(item, ["(the system file cannot be read)"]); return
        tree = systems.tree_from(obj)
        item.setText(3, (item.text(3) + "   " if item.text(3) else "") + (f"{len(tree.sources)} source(s), branches: {', '.join(tree.branches) or 'none'}" if tree.sources else "empty: Add Source… gives it a source"))
        for s in tree.sources: self.add_source_item(item, data[1], s)

    def add_source_item(self, parent: QTreeWidgetItem, system: str, s: "systems.SourceInfo") -> QTreeWidgetItem:
        c = theme.colors()
        number = lambda v: "?" if v is None else (f"{v:+d}" if v else "0")
        it = QTreeWidgetItem(parent, [s.name, number(s.charge), "?" if s.spin is None else str(s.spin), f"{s.formula} · " + (", ".join(s.branches) or "no branch yet")])
        it.setData(0, ROLE, ("source", system, s.name)); it.setForeground(0, QBrush(QColor(c["accent"])))
        it.setToolTip(0, f"A source ({s.kind or 'source'}, {s.natoms} atoms, from {systems.FORMAT_LABELS.get(s.fmt, s.fmt)}): double-click to see it and set its charge and spin.")
        for col in (1, 2): it.setTextAlignment(col, Qt.AlignCenter)
        if s.parity_ok is False:
            tip = f"{s.electrons - s.charge} electrons cannot have 2S = {s.spin}: fix the charge or the spin (double-click)."; colour = c["err"]
        elif s.origin != "user":
            tip = "Not confirmed yet. " + systems.default_note(s.fmt) + " Double-click to check them."; colour = c["warn"]
        else: tip, colour = "Totals of the source (sums of its atoms' values), set or confirmed by you. Every state uses them.", None
        for col in (1, 2):
            it.setToolTip(col, tip)
            if colour: it.setForeground(col, QBrush(QColor(colour)))
        for st in s.states:
            holds = ", ".join(x for x in ("geometry" if st.has_geometry else "", "energy" if st.has_energy else "", f"{st.n_freqs} frequencies" if st.n_freqs else "") if x) or "nothing yet"
            sit = QTreeWidgetItem(it, [st.name, "", "", holds + (f" · {st.n_comps} calculation(s)" if st.n_comps else "")]); sit.setData(0, ROLE, ("state", system, s.name, st.name))
            sit.setForeground(0, QBrush(QColor(c["ok"]))); sit.setToolTip(0, "A state of the source: double-click to see it.")
        it.setExpanded(True)
        return it

    def reload_source(self, system: str, source: str) -> None:
        """After a change: reads the system again and redraws its branch of the tree, keeping the source selected."""
        self.session.forget_systems()
        top = next((self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount()) if self.tree.topLevelItem(i).data(0, ROLE) == ("system", system)), None)
        if top is None: self.refresh(); return
        top.takeChildren(); QTreeWidgetItem(top, ["…"]); top.setExpanded(False); top.setExpanded(True); self.expand(top)
        for i in range(top.childCount()):
            if top.child(i).data(0, ROLE) == ("source", system, source): self.tree.setCurrentItem(top.child(i)); break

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
        """Create System: an empty system, only its name (its sources come with Add Source…)."""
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
        dialog = AddSourceDialog(self, names, self.selected_system())
        if not dialog.exec() or not dialog.added: return
        system = dialog.system.currentText(); self.session.systemsChanged.emit(); self.reload_source(system, dialog.added)
        QMessageBox.information(self, "Source added", f"Added '{dialog.added}' to '{system}'.\n\nCheck its charge and spin: double-click it in the tree.\n\n{systems.CLUSTER_NOTE}")

    ##### quick .xyz import #####
    def pick_files(self) -> list:
        if not self.need_environment(): return []
        paths, _ = QFileDialog.getOpenFileNames(self, "Import .xyz files", self.session.info.sources_path, "XYZ files (*.xyz);;All files (*)")
        return paths

    def import_each(self) -> None:
        for p in self.pick_files():
            try: backend.import_xyz(self.session.env, p)
            except Exception as exc: QMessageBox.warning(self, "Import failed", f"{os.path.basename(p)}: {exc}")
        self.session.systemsChanged.emit()

    def import_as_one(self) -> None:
        paths = self.pick_files()
        if not paths: return
        name, ok = QInputDialog.getText(self, "New system", f"Name of the new system ({len(paths)} source(s): " + ", ".join(systems.default_name(p) for p in paths) + "):")
        if not ok or not name.strip(): return
        try: systems.create_system(self.session.env, name.strip(), [(p, systems.default_name(p)) for p in paths])
        except Exception as exc: QMessageBox.warning(self, "System not created", str(exc)); return
        self.session.systemsChanged.emit(); self.select_system(name.strip())
