"""Point 1: Systems and Sources (several .xyz as sources of one system). Point 2: charge and spin of a source, total vs atomic, defaults visible."""
import glob
import os
import time
from pathlib import Path
import pytest

from scope.gui import backend, results, systems
from test_remote import isolated, local, WATER                              # noqa: F401  (fixtures: temp HOME, fake ssh)

FE = "7\nFe(NH3)6? no: a small iron complex\nFe 0 0 0\nN 2.0 0 0\nN -2.0 0 0\nN 0 2.0 0\nN 0 -2.0 0\nN 0 0 2.0\nN 0 0 -2.0\n"
METHYL = "4\nmethyl radical\nC 0 0 0\nH 1.08 0 0\nH -0.54 0.935 0\nH -0.54 -0.935 0\n"

def xyz(tmp_path, name, text):
    p = tmp_path / name; p.write_text(text); return str(p)

def reload(env, system):
    return results.open_system(env, system)[0]

# ---- point 1
def test_one_system_with_several_sources(local, tmp_path):
    env, info = local
    path = systems.create_system(env, "fe_sco", [(xyz(tmp_path, "fe.hs.xyz", FE), "fe.hs"), (xyz(tmp_path, "fe_ls.xyz", FE), "fe_ls")])
    tree = systems.read_tree(path)
    assert [s.name for s in tree.sources] == ["fe.hs", "fe_ls"]                                    # the dot is kept (load_single_xyz would cut it)
    assert [st.name for st in tree.sources[0].states] == ["initial"] and tree.sources[0].states[0].has_geometry
    assert os.path.isfile(os.path.join(info.sources_path, "fe_sco", "fe.hs.xyz"))
    with pytest.raises(ValueError, match="already exists"): systems.create_system(env, "fe_sco", [(xyz(tmp_path, "x.xyz", FE), "x")])
    with pytest.raises(ValueError, match="same source name"): systems.create_system(env, "dup", [(xyz(tmp_path, "a.xyz", FE), "a"), (xyz(tmp_path, "b.xyz", FE), "a")])

def test_add_a_source_to_an_existing_system(local, tmp_path):
    env, info = local
    name = systems.add_source_xyz(env, "water", xyz(tmp_path, "w2.xyz", WATER), "Water Dimer")
    assert name == "water_dimer" and [s.name for s in systems.read_tree(results.system_file(env, "water")).sources] == ["water", "water_dimer"]
    assert glob.glob(results.system_file(env, "water") + ".bak-*")                                # the file before the change is kept
    with pytest.raises(ValueError, match="already has a source"): systems.add_source_xyz(env, "water", xyz(tmp_path, "w3.xyz", WATER), "water_dimer")
    with pytest.raises(ValueError, match="safe"): systems.add_source_xyz(env, "water", xyz(tmp_path, "w4.xyz", WATER), "a;b")

def test_no_change_while_a_run_of_the_system_is_active(local, tmp_path, monkeypatch):
    env, info = local
    monkeypatch.setattr(backend, "active_local_run", lambda env_path, system: {"started": time.time()} if system == "water" else None)
    before = results.fingerprint(results.system_file(env, "water"))
    with pytest.raises(ValueError, match="active"): systems.add_source_xyz(env, "water", xyz(tmp_path, "w2.xyz", WATER), "w2")
    with pytest.raises(ValueError, match="active"): systems.set_charge_spin(env, "water", "water", charge=0, spin=0)
    assert results.fingerprint(results.system_file(env, "water")) == before

def test_backups_made_in_one_second_do_not_overwrite_each_other_and_are_bounded(tmp_path):
    f = tmp_path / "s.npy"; f.write_text("x")
    assert len({systems.backup(str(f)) for _ in range(5)}) == 5
    for _ in range(20): systems.backup(str(f))
    assert len(glob.glob(str(f) + ".bak-*")) == systems.KEEP_BACKUPS

def test_the_guard_uses_the_path_the_window_opened(local, tmp_path, monkeypatch):
    env, info = local
    seen = []
    monkeypatch.setattr(backend, "active_local_run", lambda env_path, system: seen.append(env_path))
    systems.confirm_defaults(env, "water", "water", env_path="/where/the/window/opened/it.npy")
    assert seen == ["/where/the/window/opened/it.npy"]

def test_run_checks_read_the_file_once_per_change(local, monkeypatch):
    env, info = local
    calls = []; real = systems.read_tree
    monkeypatch.setattr(systems, "read_tree", lambda f: calls.append(f) or real(f))
    f = results.system_file(env, "water")
    for _ in range(5): systems.run_checks(f)
    assert len(calls) == 1

# ---- point 2
def test_imported_source_shows_the_default_as_a_default(local):
    env, info = local
    s = systems.read_tree(results.system_file(env, "water")).sources[0]
    assert (s.charge, s.spin, s.electrons, s.origin, s.parity_ok) == (0, 0, 10, "default", True)
    assert "SCOPE default" in s.summary
    assert any("import default" in m for m in systems.run_checks(results.system_file(env, "water")))
    systems.confirm_defaults(env, "water", "water")
    assert systems.run_checks(results.system_file(env, "water")) == []

def test_an_odd_electron_count_needs_an_odd_spin(local, tmp_path):
    env, info = local
    systems.add_source_xyz(env, "water", xyz(tmp_path, "me.xyz", METHYL), "methyl")
    me = next(s for s in systems.read_tree(results.system_file(env, "water")).sources if s.name == "methyl")
    assert me.parity_ok is False and any("cannot have 2S=0" in m for m in systems.run_checks(results.system_file(env, "water")))
    with pytest.raises(ValueError, match="cannot have"): systems.set_charge_spin(env, "water", "methyl", charge=0, spin=0)
    info2 = systems.set_charge_spin(env, "water", "methyl", charge=0, spin=1)
    assert (info2.charge, info2.spin, info2.multiplicity, info2.origin, info2.parity_ok) == (0, 1, 2, "user", True)

def test_totals_go_on_the_metal_and_replace_earlier_atomic_values(local, tmp_path):
    env, info = local
    systems.add_source_xyz(env, "water", xyz(tmp_path, "fe.xyz", FE), "fe")
    systems.set_charge_spin(env, "water", "fe", charges=[1, 0, 0, 0, 0, 0, 1], spins=[0] * 7)       # an atomic assignment first
    systems.set_charge_spin(env, "water", "fe", charge=2, spin=4)                                  # then totals: no leftover on atom 7
    src = systems.find_source(reload(env, "water"), "fe")
    assert src.charge == 2 and src.spin == 4 and [a.charge for a in src.atoms] == [2, 0, 0, 0, 0, 0, 0] and src.atoms[0].spin == 4
    assert getattr(src, "gui_charge_spin") == "user" and src.spin_multiplicity == 5                 # what SCOPE writes into the inputs

def test_atomic_values_are_summed(local, tmp_path):
    env, info = local
    info2 = systems.set_charge_spin(env, "water", "water", charges=[-1, 1, 0], spins=[0, 0, 0])
    assert info2.charge == 0
    rows = systems.atom_rows(systems.find_source(reload(env, "water"), "water"))
    assert [(r.label, r.charge) for r in rows] == [("O", -1), ("H", 1), ("H", 0)] and rows[0].neighbours == [1, 2] and rows[1].neighbours == [0]
    with pytest.raises(ValueError, match="atoms"): systems.set_charge_spin(env, "water", "water", charges=[0], spins=[0])

def test_source_totals_save_parity_conflicts_and_keep_other_atomic_values(local, tmp_path):
    env, _ = local
    methyl_file = systems.create_system(env, "radical", [(xyz(tmp_path, "me.xyz", METHYL), "methyl")])
    systems.set_charge_spin(env, "water", "water", charges=[-1, 1, 0], spins=[0, 1, 1])
    water_file = results.system_file(env, "water")
    before = results.fingerprint(water_file), results.fingerprint(methyl_file)
    with pytest.raises(KeyError, match="missing"):
        systems.set_source_totals(env, {"water": ["water"], "radical": ["missing"]}, spin=0)
    assert (results.fingerprint(water_file), results.fingerprint(methyl_file)) == before

    systems.set_source_totals(env, {"water": ["water"]}, charge=2)
    src = systems.find_source(reload(env, "water"), "water")
    assert [a.charge for a in src.atoms] == [2, 0, 0] and [a.spin for a in src.atoms] == [0, 1, 1]
    systems.set_source_totals(env, {"water": ["water"], "radical": ["methyl"]}, spin=2)
    methyl = systems.read_tree(methyl_file).sources[0]
    assert (methyl.spin, methyl.origin, methyl.parity_ok) == (2, "default", False)
    systems.set_charge_spin(env, "water", "water", charges=[-1, 1, 0], spins=[0, 1, 1])
    systems.set_source_totals(env, {"water": ["water"]}, spin=0)
    assert [a.charge for a in systems.find_source(reload(env, "water"), "water").atoms] == [-1, 1, 0]

def test_qe_needs_neutral_states(local):
    env, info = local
    systems.set_charge_spin(env, "water", "water", charge=-2, spin=0)
    checks = systems.run_checks(results.system_file(env, "water"), ["qe"])
    assert any("neutral" in m for m in checks) and not any("neutral" in m for m in systems.run_checks(results.system_file(env, "water"), ["g16"]))

def test_adjacency_matrix_is_symmetric(local):
    env, info = local
    adj = systems.adjacency(systems.find_source(reload(env, "water"), "water"))
    assert adj == [[0, 1, 1], [1, 0, 0], [1, 0, 0]]

# ---- Systems page
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen"); pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])

def test_systems_page_tree_and_the_item_window(local, tmp_path):
    """The tree shows systems and sources. The details window still offers the source's states."""
    app = qapp(); from scope.gui.window import MainWindow
    from scope.gui import theme
    env, info = local
    systems.add_source_xyz(env, "water", xyz(tmp_path, "me.xyz", METHYL), "methyl")
    win = MainWindow(); win.session.set_environment(env, info); tab = win.sys_tab
    assert [tab.tree.headerItem().text(i) for i in range(tab.tree.columnCount())] == ["System / Source", "Charge", "Spin (2S)", "Formula · used by"]
    top = tab.tree.topLevelItem(0); top.setExpanded(True); app.processEvents()
    kids = [top.child(i).text(0) for i in range(top.childCount())]
    assert top.text(0) == "water" and kids == ["water", "methyl"] and all(top.child(i).childCount() == 0 for i in range(top.childCount()))
    methyl = top.child(1); c = theme.colors()
    assert (methyl.text(1), methyl.text(2)) == ("0", "0") and top.font(0).bold() and not tab.tree.expandsOnDoubleClick()
    assert top.child(0).foreground(0).color().name() == c["accent"].lower()
    assert methyl.foreground(0).color().name() == c["err"].lower()
    assert methyl.foreground(1).color().name() == c["err"].lower() and "cannot have" in methyl.toolTip(2)                       # 9 electrons and 2S = 0
    assert top.child(0).foreground(1).color().name() == c["warn"].lower() and "Not confirmed" in top.child(0).toolTip(1)
    d = tab.open_item(methyl); app.processEvents(); p = d.panel
    assert d.parent() is tab and "methyl" in d.windowTitle() and d.text.toPlainText().strip() and d.structure.chooser.currentText().startswith("methyl")
    assert d.structure.view.isVisibleTo(d.structure) and d.structure.drawing is None and d.structure.details_btn is None
    assert d.identity.text() == "Source <b>methyl</b> of System <b>water</b>"
    grid = d.layout().itemAt(0).layout()
    assert grid.cellRect(0, 0).bottom() == grid.cellRect(0, 1).bottom() and grid.cellRect(1, 0).top() == grid.cellRect(1, 1).top()
    assert grid.cellRect(0, 0).height() > grid.cellRect(1, 0).height()
    assert d.controls_scroll.horizontalScrollBar().maximum() == 0
    assert p.charge.isEnabled() and "import default" in p.origin.text() and "cannot have" in p.parity.text() and not p.save_btn.isEnabled()
    p.spin.setValue(1); assert p.save_btn.isEnabled(); p.save(); app.processEvents()
    assert "Set or confirmed by you" in d.panel.origin.text() and d.panel.info.spin == 1                                     # the window read the system again
    assert systems.find_source(reload(env, "water"), "methyl").spin == 1
    methyl = next(top.child(i) for i in range(top.childCount()) if top.child(i).text(0) == "methyl")
    assert methyl.text(2) == "1" and methyl.foreground(1).color().name() != c["warn"].lower()                                  # the tree follows
    assert methyl.foreground(0).color().name() == c["accent"].lower()
    assert d.structure.chooser.findText("methyl · initial") >= 0
    d.close()

def test_create_system_and_add_source_from_the_page(local, tmp_path, monkeypatch):
    app = qapp(); from PySide6.QtWidgets import QInputDialog, QMessageBox, QFileDialog
    from scope.gui.window import MainWindow
    from scope.gui import systems_view
    env, info = local
    win = MainWindow(); win.session.set_environment(env, info); tab = win.sys_tab
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: ("pair", True)))
    tab.create_system(); app.processEvents()
    assert "pair" in [r.name for r in tab.rows] and tab.selected_system() == "pair" and systems.read_tree(results.system_file(env, "pair")).sources == []
    shown = []
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: shown.append(a[2]) or QMessageBox.Ok))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: shown.append("WARN " + a[2]) or QMessageBox.Ok))
    path = xyz(tmp_path, "geometry.txt", METHYL)                                                                               # any name: the format is the user's choice
    monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: (path, "")))
    def fill(dialog):
        dialog.pick_file(); assert dialog.fmt() == "xyz" and dialog.name.text() == "geometry" and not dialog.cif.isEnabled()
        dialog.name.setText("radical"); dialog.add(); return dialog.added != ""
    monkeypatch.setattr(systems_view.AddSourceDialog, "exec", lambda self: fill(self))
    tab.select_system("pair"); tab.add_source(); app.processEvents()
    assert [s.name for s in systems.read_tree(results.system_file(env, "pair")).sources] == ["radical"] and any("Added 'radical'" in m for m in shown)
    assert os.path.isfile(os.path.join(info.sources_path, "pair", "radical.xyz"))

def test_system_toolbar_reflows_and_checkboxes_toggle_groups(local, tmp_path):
    app = qapp()
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from scope.gui.systems_view import SystemsTab
    from scope.gui.window import Session

    env, info = local
    systems.create_system(env, "other")
    systems.add_source_xyz(env, "water", xyz(tmp_path, "second.xyz", WATER), "second")
    tab = SystemsTab(Session()); tab.session.set_environment(env, info); tab.resize(900, 400); tab.show(); app.processEvents()
    def x(widget): return widget.mapTo(tab, widget.rect().topLeft()).x()
    assert x(tab.system_info_btn) - x(tab.systems_btn) - tab.systems_btn.width() <= 3
    assert x(tab.source_info_btn) - x(tab.sources_btn) - tab.sources_btn.width() <= 3
    assert x(tab.refresh_btn) - x(tab.source_info_btn) - tab.source_info_btn.width() >= 40
    tab.resize(350, 400); app.processEvents()
    assert tab.refresh_btn.mapTo(tab, tab.refresh_btn.rect().topLeft()).y() > tab.systems_btn.mapTo(tab, tab.systems_btn.rect().topLeft()).y()
    tab.expand_all(); app.processEvents()
    other, water = tab.tree.topLevelItem(0), tab.tree.topLevelItem(1)
    def double(item):
        point = tab.tree.checkbox_rect(item).center()
        QTest.mouseClick(tab.tree.viewport(), Qt.LeftButton, pos=point)
        QTest.mouseDClick(tab.tree.viewport(), Qt.LeftButton, pos=point)
    double(water.child(0))
    assert tab.checked_items() == ([], {"water": ["water", "second"]}) and not tab.archive_btn.isEnabled()
    double(water.child(1))
    assert tab.checked_items() == ([], {})
    double(water)
    assert tab.checked_items() == (["other", "water"], {}) and tab.archive_btn.isEnabled()
    double(other)
    assert tab.checked_items() == ([], {}) and not tab.remove_btn.isEnabled() and tab.dialog is None
    tab.close()

def test_system_tree_modifier_clicks_check_ranges_and_individual_rows(local, tmp_path):
    app = qapp()
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from scope.gui.systems_view import SystemsTab
    from scope.gui.window import Session

    env, info = local
    for name in ("alpha", "beta", "gamma"): systems.create_system(env, name)
    for name in ("second", "third"): systems.add_source_xyz(env, "water", xyz(tmp_path, f"{name}.xyz", WATER), name)
    tab = SystemsTab(Session()); tab.session.set_environment(env, info); tab.resize(900, 400); tab.show(); tab.expand_all(); app.processEvents()
    alpha, beta, gamma, water = [tab.tree.topLevelItem(i) for i in range(4)]
    def click(item, modifiers=Qt.NoModifier, checkbox=False):
        area = tab.tree.checkbox_rect(item)
        p = area.center() if checkbox else QPoint(area.right() + 10, area.center().y())
        QTest.mouseClick(tab.tree.viewport(), Qt.LeftButton, modifiers, p)
    click(alpha); click(gamma, Qt.ShiftModifier)
    assert tab.checked_items() == (["alpha", "beta", "gamma"], {})
    click(beta, Qt.ControlModifier, checkbox=True)
    assert tab.checked_items() == (["alpha", "gamma"], {})
    click(water, Qt.ControlModifier | Qt.ShiftModifier)
    assert tab.checked_items() == (["alpha", "beta", "gamma", "water"], {})
    click(water, Qt.MetaModifier)
    assert tab.checked_items() == (["alpha", "beta", "gamma"], {})
    click(water.child(0), checkbox=True); click(water.child(2), Qt.ShiftModifier)
    assert tab.checked_items() == (["alpha", "beta", "gamma"], {"water": ["water", "second", "third"]})
    click(water.child(1), Qt.ShiftModifier, checkbox=True)
    assert tab.checked_items() == (["alpha", "beta", "gamma"], {"water": ["water", "second"]})
    tab.close()

def test_header_bulk_totals_warn_and_save_only_checked_sources(local, tmp_path, monkeypatch):
    app = qapp()
    from PySide6.QtCore import Qt, QThreadPool
    from PySide6.QtTest import QTest
    from scope.gui import theme
    from scope.gui.systems_view import SourceTotalsDialog, SystemsTab
    from scope.gui.window import Session

    env, info = local
    for name in ("second", "third"): systems.add_source_xyz(env, "water", xyz(tmp_path, f"{name}.xyz", WATER), name)
    tab = SystemsTab(Session()); tab.session.set_environment(env, info); tab.resize(800, 400); tab.show(); app.processEvents()
    top = tab.tree.topLevelItem(0)
    charge, spin = tab.header.buttons[1], tab.header.buttons[2]
    top.setCheckState(0, Qt.Checked)
    assert not charge.isEnabled() and not spin.isEnabled()
    for i in (0, 1): top.child(i).setCheckState(0, Qt.Checked)
    assert charge.isEnabled() and spin.isEnabled() and charge.width() > 0 and charge.height() > 0

    states, labels = [], []
    def fill(dialog):
        states.append(dialog.save_btn.isEnabled())
        labels.append(dialog.mult.text())
        dialog.charge.setText("-")
        states.append(dialog.save_btn.isEnabled())
        dialog.spin.setText("4")
        labels.append(dialog.mult.text())
        dialog.charge.setText("1")
        dialog.spin.clear()
        states.append((dialog.parity.property("kind"), dialog.parity.text(), dialog.save_btn.isEnabled()))
        dialog.spin.setText("1")
        labels.append(dialog.mult.text())
        states.append((dialog.parity.text(), dialog.save_btn.isEnabled()))
        dialog.spin.clear()
        labels.append(dialog.mult.text())
        return dialog.save_btn.isEnabled()
    monkeypatch.setattr(SourceTotalsDialog, "exec", fill)
    QTest.mouseClick(charge, Qt.LeftButton)
    assert states == [False, False, ("err", "Sources incompatible with that Charge/Spin combination have been detected:\nwater / water\nwater / second", True), ("", True)]
    assert labels == ["", "multiplicity 5 (quintet)", "multiplicity 2 (doublet)", ""]
    assert QThreadPool.globalInstance().waitForDone(3000)
    app.processEvents()
    assert tab.checked_items() == (["water"], {"water": ["water", "second"]})
    assert [(s.charge, s.spin, s.parity_ok) for s in systems.read_tree(results.system_file(env, "water")).sources] == [(1, 0, False), (1, 0, False), (0, 0, True)]
    top = tab.tree.topLevelItem(0); c = theme.colors()
    assert all(top.child(i).foreground(col).color().name() == c["err"].lower() for i in (0, 1) for col in (0, 1, 2))
    assert top.child(2).foreground(0).color().name() == c["accent"].lower()
    tab.close()

def test_archive_can_be_imported_with_its_source_files_and_branch_results(local):
    from scope.read_write import load_binary

    env, info = local
    system = reload(env, "water")
    branch = system.add_branch("original"); branch.set_status("finished"); system.save()
    output = Path(branch.path) / "opt.log"; output.write_text("saved output")
    archive = Path(systems.retire_system(info, "water", archive=True))
    binary = archive / "Systems" / "water" / "water.npy"
    original = binary.read_bytes()
    assert not output.exists()
    assert systems.import_system(env, str(binary), load_binary(str(binary))) == "water"
    assert output.read_text() == "saved output" and binary.read_bytes() == original
    assert Path(info.sources_path, "water", "water.xyz").is_file()
    assert Path(info.systems_path, "water", "original_FINISHED").is_file()
    with pytest.raises(FileExistsError): systems.import_system(env, str(binary), load_binary(str(binary)))

def test_rdkit_and_cell2mol_sources(local, tmp_path):
    """Point 2 of the code owner: a source can be an XYZ, a cell2mol cell (with its .cif, as scope_sco needs) or an RDKit molecule."""
    import pickle
    env, info = local
    systems.create_system(env, "mix")
    rd = pytest.importorskip("rdkit.Chem"); from rdkit.Chem import AllChem
    m = rd.AddHs(rd.MolFromSmiles("[CH2-]C")); AllChem.EmbedMolecule(m, randomSeed=1); pickle.dump(m, open(tmp_path / "anion.data", "wb"))
    assert systems.add_source(env, "mix", "rdkit", str(tmp_path / "anion.data"), "anion") == "anion"
    s = next(x for x in systems.read_tree(results.system_file(env, "mix")).sources if x.name == "anion")
    assert (s.fmt, s.charge, s.natoms) == ("rdkit", -1, 7) and "RDKit" in systems.default_note(s.fmt) and os.path.isfile(os.path.join(info.sources_path, "mix", "anion.data"))
    flat = rd.MolFromSmiles("CC"); AllChem.EmbedMolecule(flat, randomSeed=1); pickle.dump(flat, open(tmp_path / "flat.pkl", "wb"))
    with pytest.raises(ValueError, match="implicit"): systems.add_source(env, "mix", "rdkit", str(tmp_path / "flat.pkl"), "flat")
    with pytest.raises(ValueError, match="pickled RDKit"): systems.add_source(env, "mix", "rdkit", xyz(tmp_path, "w.xyz", WATER), "w")
    with pytest.raises(ValueError, match="XYZ"): systems.add_source(env, "mix", "xyz", str(tmp_path / "flat.pkl"), "f2")
    with pytest.raises(ValueError, match="cell2mol cell"): systems.add_source(env, "mix", "cell2mol", str(tmp_path / "flat.pkl"), "c")
    gmol = os.path.join(os.environ.get("SCOPE_TUTORIALS", ""), "Data", "1-Tutorial_1", "Sources", "ABITEM", "Cell_ABITEM.gmol")
    if not os.path.isfile(gmol): pytest.skip("set SCOPE_TUTORIALS to the Scope_Tutorials folder for the cell2mol part")
    pytest.importorskip("cell2mol")
    folder = tmp_path / "c2m"; folder.mkdir(); import shutil; shutil.copy(gmol, folder); (folder / "ABITEM.cif").write_text(CIF)
    assert systems.matching_cif(str(folder / "Cell_ABITEM.gmol")) == str(folder / "ABITEM.cif")
    assert systems.add_source(env, "mix", "cell2mol", str(folder / "Cell_ABITEM.gmol"), "abitem", cif=str(folder / "ABITEM.cif")) == "abitem"
    cell = systems.find_source(reload(env, "mix"), "abitem")
    assert cell.object_type == "cell" and cell.cif.path == os.path.join(info.sources_path, "mix", "abitem", "ABITEM.cif") and cell.gui_source_format == "cell2mol"
    assert sorted(os.listdir(os.path.join(info.sources_path, "mix", "abitem"))) == ["ABITEM.cif", "Cell_ABITEM.gmol"]                  # the folder scope_sco reads
    assert systems.add_source(env, "mix", "cell2mol", str(folder / "Cell_ABITEM.gmol"), "without_cif") == "without_cif"
    assert not hasattr(systems.find_source(reload(env, "mix"), "without_cif"), "cif")

CIF = """data_ABITEM
_journal_year 2020
_journal_name_full 'Test'
_journal_volume 1
_journal_page_first 1
_publ_author_name
"A. Author"
_chemical_name_systematic
;
test
;
_diffrn_ambient_temperature 120
_symmetry_space_group_name_H-M 'P -1'
loop_
_symmetry_equiv_pos_as_xyz
1 x,y,z
2 -x,-y,-z
_cell_length_a 10.0
"""
