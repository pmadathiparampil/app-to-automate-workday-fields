"""
Workday Autofill: desktop app.

Paste a job link, click Open, sign in, and the app fills each application page
from your saved info. Edit your info on the "My Info" tab; no JSON editing.
"""

import html
import json
import queue
import re
import sys
import time
from contextlib import redirect_stdout
from pathlib import Path

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QFont, QTextCursor
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QFormLayout, QGridLayout, QGroupBox, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QMainWindow, QMessageBox, QPlainTextEdit,
    QPushButton, QSplitter, QTabWidget, QTextEdit, QVBoxLayout, QWidget,
)

import workday_fill as wf

HERE = Path(__file__).resolve().parent
PROFILE_PATH = HERE / "profile.json"
EXAMPLE_PATH = HERE / "profile.example.json"
if not PROFILE_PATH.exists() and EXAMPLE_PATH.exists():
    PROFILE_PATH.write_text(EXAMPLE_PATH.read_text(encoding="utf-8"), encoding="utf-8")
DATE_RX = re.compile(r"^(\d{2}/\d{4}|\d{4})?$")


# --------------------------------------------------------------------------- #
# Browser worker: owns Playwright on its own thread
# --------------------------------------------------------------------------- #

class _SignalWriter:
    def __init__(self, signal):
        self.signal, self.buf = signal, ""

    def write(self, s):
        self.buf += s
        while "\n" in self.buf:
            line, self.buf = self.buf.split("\n", 1)
            self.signal.emit(line)

    def flush(self):
        pass


PAGE_SIG_JS = """
() => {
  const h = document.querySelector('[data-automation-id="pageHeaderTitleText"], h2, h1');
  const n = document.querySelectorAll('input:not([type=hidden]), textarea').length;
  return (h ? h.textContent.trim() : '') + '|' + n;
}
"""


class BrowserWorker(QThread):
    line = Signal(str)
    status = Signal(str)

    def __init__(self):
        super().__init__()
        self.q = queue.Queue()
        self.auto = True
        self._last_sig = None
        self._closed = True

    def send(self, cmd, arg=None):
        self.q.put((cmd, arg))

    def _launch(self, p):
        opts = dict(user_data_dir=str(wf.BROWSER_DIR), headless=False, no_viewport=True)
        try:
            ctx = p.chromium.launch_persistent_context(channel="chrome", **opts)
        except Exception:
            ctx = p.chromium.launch_persistent_context(**opts)
        self._closed = False
        ctx.on("close", lambda *_: setattr(self, "_closed", True))
        return ctx

    def _alive(self, ctx):
        return ctx is not None and not self._closed

    def _fill(self, ctx):
        profile = json.loads(PROFILE_PATH.read_text(encoding="utf-8"))
        page = wf.active_page(ctx)
        self.status.emit("Filling...")
        wf.fill_page(page, profile)
        try:
            self._last_sig = page.url + page.evaluate(PAGE_SIG_JS)
        except Exception:
            pass
        self.status.emit("Ready")

    def _maybe_autofill(self, ctx):
        """Fill once whenever a new Workday application step appears."""
        try:
            page = wf.active_page(ctx)
            if "workday" not in page.url.lower():
                return
            sig = page.url + page.evaluate(PAGE_SIG_JS)
            n_inputs = int(sig.rsplit("|", 1)[1])
            if sig != self._last_sig and n_inputs >= 3:
                time.sleep(1.5)  # let the step finish loading
                sig2 = page.url + page.evaluate(PAGE_SIG_JS)
                if sig2 == sig:
                    self._fill(ctx)
        except Exception:
            pass

    def run(self):
        from playwright.sync_api import sync_playwright
        with redirect_stdout(_SignalWriter(self.line)):
            with sync_playwright() as p:
                ctx = None
                while True:
                    try:
                        cmd, arg = self.q.get(timeout=1.5)
                    except queue.Empty:
                        if self._alive(ctx) and self.auto:
                            self._maybe_autofill(ctx)
                        continue
                    if cmd == "quit":
                        break
                    try:
                        if ctx is None or not self._alive(ctx):
                            self.status.emit("Opening browser...")
                            ctx = self._launch(p)
                        if cmd == "open":
                            page = wf.active_page(ctx)
                            self.status.emit("Loading job...")
                            page.goto(arg)
                            self._last_sig = None
                            print("Opened the job. Sign in and start the application.")
                        elif cmd == "fill":
                            self._fill(ctx)
                        self.status.emit("Ready")
                    except Exception as e:
                        print(f"  ERROR  {str(e).splitlines()[0][:120]}")
                        self.status.emit("Ready")
                        if not self._alive(ctx):
                            ctx = None
                if ctx is not None:
                    try:
                        ctx.close()
                    except Exception:
                        pass


# --------------------------------------------------------------------------- #
# Apply tab
# --------------------------------------------------------------------------- #

STATUS_COLORS = {"FILLED": "#2e7d4f", "FIXED": "#2e7d4f", "PICKED": "#2e7d4f", "ok": "#6b7780",
                 "SKIP": "#b45309", "YOU": "#b45309", "CHECK": "#b45309", "NOTE": "#1d5f8a",
                 "ERROR": "#b42318"}


class ApplyTab(QWidget):
    def __init__(self, worker):
        super().__init__()
        self.worker = worker
        lay = QVBoxLayout(self)

        row = QHBoxLayout()
        self.link = QLineEdit()
        self.link.setPlaceholderText("Paste the Workday job link here")
        self.link.returnPressed.connect(self.open_link)
        open_btn = QPushButton("Open")
        open_btn.clicked.connect(self.open_link)
        row.addWidget(self.link, 1)
        row.addWidget(open_btn)
        lay.addLayout(row)

        row2 = QHBoxLayout()
        self.fill_btn = QPushButton("Fill this page")
        self.fill_btn.setMinimumHeight(40)
        f = self.fill_btn.font(); f.setPointSize(f.pointSize() + 2); f.setBold(True)
        self.fill_btn.setFont(f)
        self.fill_btn.clicked.connect(lambda: self.worker.send("fill"))
        self.auto = QCheckBox("Fill each new page automatically")
        self.auto.setChecked(True)
        self.auto.toggled.connect(lambda on: setattr(self.worker, "auto", on))
        row2.addWidget(self.fill_btn, 1)
        row2.addWidget(self.auto)
        lay.addLayout(row2)

        self.status = QLabel("Paste a link and click Open.")
        lay.addWidget(self.status)

        self.log = QTextEdit()
        self.log.setReadOnly(True)
        mono = QFont("Consolas"); mono.setStyleHint(QFont.Monospace)
        self.log.setFont(mono)
        lay.addWidget(self.log, 1)

        hint = QLabel("Green = done · Orange = do it yourself · The app never clicks Save and Continue or Submit.")
        hint.setStyleSheet("color:#6b7780")
        lay.addWidget(hint)

        worker.line.connect(self.add_line)
        worker.status.connect(self.status.setText)

    def open_link(self):
        url = self.link.text().strip()
        if not url.startswith("http"):
            QMessageBox.warning(self, "Link", "Paste a full job link starting with https://")
            return
        self.log.clear()
        self.worker.send("open", url)

    def add_line(self, text):
        word = text.strip().split(" ")[0] if text.strip() else ""
        color = STATUS_COLORS.get(word)
        safe = html.escape(text).replace(" ", "&nbsp;")
        if color:
            safe = f'<span style="color:{color}">{safe}</span>'
        elif text and not text.startswith(" "):
            safe = f"<b>{safe}</b>"
        else:
            safe = f"<span>{safe}</span>"
        self.log.append(safe)
        self.log.moveCursor(QTextCursor.End)


# --------------------------------------------------------------------------- #
# My Info tab: edit profile.json through forms
# --------------------------------------------------------------------------- #

class ListEditor(QWidget):
    """A list on the left, a form for the selected item on the right."""

    def __init__(self, items, label_fn, build_form, load_item, save_item, new_item):
        super().__init__()
        self.items, self.label_fn = items, label_fn
        self.load_item, self.save_item, self.new_item = load_item, save_item, new_item
        self.cur = -1

        lay = QHBoxLayout(self)
        left = QVBoxLayout()
        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._select)
        left.addWidget(self.list, 1)
        btns = QGridLayout()
        for i, (txt, fn) in enumerate([("Add", self._add), ("Remove", self._remove),
                                       ("Move up", lambda: self._move(-1)), ("Move down", lambda: self._move(1))]):
            b = QPushButton(txt); b.clicked.connect(fn); btns.addWidget(b, i // 2, i % 2)
        left.addLayout(btns)
        lw = QWidget(); lw.setLayout(left); lw.setMaximumWidth(280)
        lay.addWidget(lw)

        self.form_widget = build_form()
        lay.addWidget(self.form_widget, 1)
        self._refresh()
        if self.items:
            self.list.setCurrentRow(0)

    def _refresh(self):
        self.list.blockSignals(True)
        self.list.clear()
        for it in self.items:
            self.list.addItem(self.label_fn(it))
        self.list.blockSignals(False)

    def commit(self):
        if 0 <= self.cur < len(self.items):
            self.save_item(self.items[self.cur])
            self.list.item(self.cur).setText(self.label_fn(self.items[self.cur]))

    def _select(self, row):
        self.commit()
        self.cur = row
        if 0 <= row < len(self.items):
            self.form_widget.setEnabled(True)
            self.load_item(self.items[row])
        else:
            self.form_widget.setEnabled(False)

    def _add(self):
        self.commit()
        self.items.append(self.new_item())
        self._refresh()
        self.cur = -1
        self.list.setCurrentRow(len(self.items) - 1)

    def _remove(self):
        r = self.list.currentRow()
        if r < 0:
            return
        self.items.pop(r)
        self.cur = -1
        self._refresh()
        self.list.setCurrentRow(min(r, len(self.items) - 1))

    def _move(self, d):
        r = self.list.currentRow()
        j = r + d
        if r < 0 or not (0 <= j < len(self.items)):
            return
        self.commit()
        self.items[r], self.items[j] = self.items[j], self.items[r]
        self.cur = -1
        self._refresh()
        self.list.setCurrentRow(j)


def _attempts_to_text(attempts):
    if isinstance(attempts, list):
        return ", ".join(a["search"] if isinstance(a, dict) else str(a) for a in attempts)
    return attempts or ""


def _text_to_attempts(text):
    out = []
    for t in [x.strip() for x in text.split(",") if x.strip()]:
        out.append({"search": t, "pick": re.escape(t.lower())})
    return out


class InfoTab(QWidget):
    def __init__(self):
        super().__init__()
        self.data = json.loads(PROFILE_PATH.read_text(encoding="utf-8"))
        lay = QVBoxLayout(self)
        tabs = QTabWidget()
        lay.addWidget(tabs, 1)

        # Personal
        pers = QWidget(); pf = QFormLayout(pers)
        self.p_fields = {}
        p = self.data.setdefault("personal", {})
        for key, label in [("first_name", "First name"), ("last_name", "Last name"), ("email", "Email"),
                           ("phone", "Phone"), ("address_line_1", "Street address"), ("city", "City"),
                           ("postal_code", "ZIP / postal code"), ("linkedin", "LinkedIn URL")]:
            e = QLineEdit(p.get(key, "")); self.p_fields[key] = e; pf.addRow(label, e)
        tabs.addTab(pers, "Personal")

        # Jobs
        self.jobs = self.data.setdefault("work_experience", [])
        tabs.addTab(self._job_editor(), "Work Experience")

        # Education
        self.schools = self.data.setdefault("education", [])
        tabs.addTab(self._edu_editor(), "Education")

        # Websites
        web = QWidget(); wl = QVBoxLayout(web)
        wl.addWidget(QLabel("One link per line:"))
        self.web = QPlainTextEdit("\n".join(self.data.get("websites", [])))
        wl.addWidget(self.web)
        tabs.addTab(web, "Websites")

        save = QPushButton("Save my info")
        save.setMinimumHeight(34)
        save.clicked.connect(self.save)
        lay.addWidget(save)

    # ---- jobs
    def _job_editor(self):
        w = {}

        def build():
            box = QGroupBox("Job")
            f = QFormLayout(box)
            for k, lbl in [("title", "Job title"), ("company", "Company"), ("location", "Location"),
                           ("from", "From (MM/YYYY)"), ("to", "To (MM/YYYY)")]:
                w[k] = QLineEdit(); f.addRow(lbl, w[k])
            w["current"] = QCheckBox("I currently work here")
            w["current"].toggled.connect(lambda on: w["to"].setEnabled(not on))
            f.addRow("", w["current"])
            w["description"] = QPlainTextEdit()
            f.addRow("Description\n(one bullet\nper line)", w["description"])
            return box

        def load(j):
            for k in ("title", "company", "location", "from", "to"):
                w[k].setText(j.get(k, ""))
            w["current"].setChecked(bool(j.get("current")))
            d = j.get("description", [])
            w["description"].setPlainText("\n".join(d) if isinstance(d, list) else d)

        def save(j):
            for k in ("title", "company", "location", "from", "to"):
                j[k] = w[k].text().strip()
            j["current"] = w["current"].isChecked()
            if j["current"]:
                j["to"] = ""
            j["description"] = [l.strip() for l in w["description"].toPlainText().splitlines() if l.strip()]

        self.job_ed = ListEditor(self.jobs, lambda j: f"{j.get('company') or 'New job'} ({j.get('from', '')})",
                                 build, load, save,
                                 lambda: {"title": "", "company": "", "location": "", "current": False,
                                          "from": "", "to": "", "description": []})
        return self.job_ed

    # ---- education
    def _edu_editor(self):
        w = {}

        def build():
            box = QGroupBox("School")
            f = QFormLayout(box)
            w["name"] = QLineEdit(); f.addRow("School name", w["name"])
            w["school"] = QLineEdit(); f.addRow("School search\n(comma-separated)", w["school"])
            w["degree"] = QLineEdit(); f.addRow("Degree choices\n(comma-separated)", w["degree"])
            w["field"] = QLineEdit(); f.addRow("Field of study\n(comma-separated)", w["field"])
            w["gpa"] = QLineEdit(); f.addRow("GPA", w["gpa"])
            w["from"] = QLineEdit(); f.addRow("From (YYYY)", w["from"])
            w["to"] = QLineEdit(); f.addRow("To (YYYY)", w["to"])
            w["not_listed"] = QLineEdit(); f.addRow("Name to type if\n'not listed'", w["not_listed"])
            w["skip"] = QCheckBox("Leave this school out of applications"); f.addRow("", w["skip"])
            hint = QLabel("Choices are tried in order; the first one Workday lists gets picked.")
            hint.setStyleSheet("color:#6b7780"); hint.setWordWrap(True)
            f.addRow("", hint)
            return box

        def load(s):
            s.setdefault("_orig", {})
            w["name"].setText(s.get("name", ""))
            w["school"].setText(_attempts_to_text(s.get("school")))
            w["degree"].setText(", ".join(s.get("degree", []) or []))
            w["field"].setText(_attempts_to_text(s.get("field_of_study")))
            w["gpa"].setText(s.get("gpa", ""))
            w["from"].setText(s.get("from", ""))
            w["to"].setText(s.get("to", ""))
            w["not_listed"].setText(s.get("school_name_if_not_listed", ""))
            w["skip"].setChecked(bool(s.get("skip")))
            s["_orig"] = {"school": w["school"].text(), "field": w["field"].text()}

        def save(s):
            orig = s.get("_orig", {})
            s["name"] = w["name"].text().strip()
            # Only rebuild search rules you actually changed, so tuned ones (like ASU Tempe) stay intact
            if w["school"].text() != orig.get("school"):
                s["school"] = _text_to_attempts(w["school"].text())
            if w["field"].text() != orig.get("field"):
                s["field_of_study"] = _text_to_attempts(w["field"].text())
            s["degree"] = [x.strip() for x in w["degree"].text().split(",") if x.strip()]
            s["gpa"] = w["gpa"].text().strip()
            s["from"] = w["from"].text().strip()
            s["to"] = w["to"].text().strip()
            nl = w["not_listed"].text().strip()
            if nl:
                s["school_name_if_not_listed"] = nl
            else:
                s.pop("school_name_if_not_listed", None)
            s["skip"] = w["skip"].isChecked()
            s["_orig"] = {"school": w["school"].text(), "field": w["field"].text()}

        self.edu_ed = ListEditor(self.schools, lambda s: (s.get("name") or "New school") + ("  (skipped)" if s.get("skip") else ""),
                                 build, load, save,
                                 lambda: {"name": "", "school": [], "degree": [], "field_of_study": [],
                                          "gpa": "", "from": "", "to": ""})
        return self.edu_ed

    # ---- save
    def save(self):
        self.job_ed.commit()
        self.edu_ed.commit()
        for k, e in self.p_fields.items():
            self.data["personal"][k] = e.text().strip()
        self.data["websites"] = [l.strip() for l in self.web.toPlainText().splitlines() if l.strip()]

        bad = []
        for j in self.jobs:
            for k in ("from", "to"):
                if not DATE_RX.match(j.get(k, "")):
                    bad.append(f"{j.get('company')}: {k} '{j.get(k)}'")
        for s in self.schools:
            for k in ("from", "to"):
                if not DATE_RX.match(s.get(k, "")):
                    bad.append(f"{s.get('name')}: {k} '{s.get(k)}'")
        if bad:
            QMessageBox.warning(self, "Check these dates",
                                "Use MM/YYYY for jobs and YYYY for schools:\n\n" + "\n".join(bad))
            return

        out = json.loads(json.dumps(self.data))
        for s in out.get("education", []):
            s.pop("_orig", None)
        PROFILE_PATH.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
        QMessageBox.information(self, "Saved", "Your info is saved. The next fill uses it.")


# --------------------------------------------------------------------------- #

class Main(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Workday Autofill")
        self.resize(980, 680)
        self.worker = BrowserWorker()
        self.worker.start()
        tabs = QTabWidget()
        tabs.addTab(ApplyTab(self.worker), "Apply")
        tabs.addTab(InfoTab(), "My Info")
        self.setCentralWidget(tabs)

    def closeEvent(self, e):
        self.worker.send("quit")
        self.worker.wait(5000)
        e.accept()


def main():
    app = QApplication(sys.argv)
    app.setStyleSheet("""
        QPushButton { padding: 6px 12px; }
        QLineEdit, QPlainTextEdit, QTextEdit { padding: 4px; }
    """)
    w = Main()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
