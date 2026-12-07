#!/usr/bin/env python3
"""
Workday application autofill, human in the loop.

Opens a Chrome window. You sign in and move through the application yourself.
On each page, press Enter in this terminal and the script fills every field it
recognizes from profile.json:

  - empty fields are filled
  - fields that don't exactly match profile.json are replaced
  - fields that already match are left alone
  - anything it can't find or can't type into is skipped and listed

It never clicks Next, Save or Submit. Uploads and dropdowns are left to you.

Usage:
    python workday_fill.py                  # opens a blank window
    python workday_fill.py "<job URL>"      # opens straight to the job
"""

import json
import re
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
PROFILE_PATH = HERE / "profile.json"
EXAMPLE_PATH = HERE / "profile.example.json"
if not PROFILE_PATH.exists() and EXAMPLE_PATH.exists():
    PROFILE_PATH.write_text(EXAMPLE_PATH.read_text(encoding="utf-8"), encoding="utf-8")
BROWSER_DIR = HERE / "browser_profile"   # keeps your Workday logins between runs

# Section titles Workday shows on the "My Experience" page. Used to keep each
# section's entries and "Add" buttons from bleeding into the next section.
ALL_SECTIONS = ["Work Experience", "Education", "Certifications", "Languages",
                "Skills", "Resume/CV", "Websites", "Social Network URLs"]


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #

def norm(s):
    return re.sub(r"\s+", " ", (s or "")).strip()


def log(status, name, extra=""):
    print(f"  {status:<6} {name}" + (f"  ({extra})" if extra else ""))


def short_err(e):
    return str(e).splitlines()[0][:90]


def others(title):
    return [s for s in ALL_SECTIONS if s != title]


def text_inputs(loc):
    return loc.locator(
        "input:not([type=checkbox]):not([type=radio]):not([type=hidden]):not([type=file]), textarea")


LABEL_TAG_JS = r"""
(root, [pattern, attr]) => {
  root = root || document;
  root.querySelectorAll(`[${attr}]`).forEach(e => e.removeAttribute(attr));
  const rx = new RegExp(pattern, 'i');
  const ctl = 'input:not([type=hidden]):not([type=file]):not([type=checkbox]):not([type=radio]), textarea';
  const labels = [...root.querySelectorAll('label,span,div,p')].filter(e =>
      !e.querySelector(ctl) && !e.closest('h1,h2,h3,h4,h5,h6,[role="heading"]') &&
      e.textContent.trim().length < 60 && rx.test(e.textContent.trim()));
  const seen = new Set();
  let n = 0;
  const take = (inp) => { if (inp && !seen.has(inp)) { seen.add(inp); inp.setAttribute(attr, '1'); n++; } return !!inp; };
  for (const lab of labels) {
    // 1) a control right after the label
    let sib = lab.nextElementSibling, done = false;
    for (let k = 0; k < 3 && sib && !done; k++, sib = sib.nextElementSibling) {
      if (sib.matches(ctl)) done = take(sib);
      else { const inner = sib.querySelectorAll(ctl); if (inner.length === 1) done = take(inner[0]); }
    }
    if (done) continue;
    // 2) a small wrapper around label + one control
    let el = lab;
    for (let k = 0; k < 4 && el; k++) {
      el = el.parentElement;
      if (!el || el === root) break;
      const ins = el.querySelectorAll(ctl);
      if (ins.length > 2) break;
      if (ins.length) { take(ins[0]); break; }
    }
  }
  return n;
}
"""


def by_label(scope, label_rx):
    """Fields whose label matches, by real <label for> links first, then by nearby text."""
    loc = scope.get_by_label(re.compile(label_rx, re.I))
    if loc.count():
        return loc
    attr = "data-wdfill-l" + str(abs(hash(label_rx)) % 100000)
    if hasattr(scope, "goto"):  # a Page
        scope.evaluate(f"([p, a]) => ({LABEL_TAG_JS})(document, [p, a])", [label_rx, attr])
    else:
        scope.evaluate(LABEL_TAG_JS, [label_rx, attr])
    return scope.locator(f"[{attr}]")


def find_field(scope, auto_ids, label_rx):
    """Locate a field inside `scope`: Workday automation id first, then label text."""
    for aid in auto_ids:
        loc = scope.locator(f'[data-automation-id="{aid}"]')
        if loc.count():
            inner = text_inputs(loc.first)
            if inner.count():
                return inner
            cb = loc.first.locator("input[type=checkbox]")
            if cb.count():
                return cb
            return loc
    return by_label(scope, label_rx)


def all_fields(page, auto_ids, label_rx):
    """Every matching field on the page (used to count entries)."""
    for aid in auto_ids:
        loc = page.locator(
            f'input[data-automation-id="{aid}"], textarea[data-automation-id="{aid}"], '
            f'[data-automation-id="{aid}"] input, [data-automation-id="{aid}"] textarea')
        if loc.count():
            return loc
    return by_label(page, label_rx)


def type_into(el, text):
    el.click()
    el.press("Control+A")
    el.press("Backspace")
    if hasattr(el, "press_sequentially"):
        el.press_sequentially(text, delay=40)
    else:
        el.type(text, delay=40)


# --------------------------------------------------------------------------- #
# Field setters
# --------------------------------------------------------------------------- #

def set_text(loc, value, name, quiet_if_missing=False):
    if value is None or norm(value) == "":
        return
    try:
        if loc.count() == 0:
            if not quiet_if_missing:
                log("SKIP", name, "field not found")
            return
        el = loc.first
        if not el.is_visible() or not el.is_editable():
            log("SKIP", name, "not a plain text field")
            return
        current = el.input_value()
        if norm(current) == norm(value):
            log("ok", name)
            return
        el.click()
        el.fill(value)
        el.press("Tab")
        log("FILLED" if not norm(current) else "FIXED", name)
    except Exception as e:
        log("SKIP", name, short_err(e))


def set_checkbox(loc, want, name):
    try:
        if loc.count() == 0:
            log("SKIP", name, "checkbox not found")
            return
        el = loc.first
        if el.is_checked() == bool(want):
            log("ok", name)
            return
        try:
            el.set_checked(bool(want), force=True)
        except Exception:
            el.click(force=True)
        time.sleep(0.3)
        log("FIXED", name)
    except Exception as e:
        log("SKIP", name, short_err(e))


TAG_DATE_JS = """
(root, [pattern, attr]) => {
  root.querySelectorAll(`[${attr}]`).forEach(e => e.removeAttribute(attr));
  const rx = new RegExp(pattern, 'i');
  const labels = [...root.querySelectorAll('label,legend,span,div,p')].filter(e =>
      !e.querySelector('input') && e.textContent.trim().length < 40 && rx.test(e.textContent.trim()));
  for (const lab of labels) {
    let el = lab;
    for (let k = 0; k < 6 && el; k++) {
      el = el.parentElement;
      if (!el) break;
      const ins = [...el.querySelectorAll('input')].filter(i => !['checkbox','radio','hidden','file'].includes(i.type));
      if (ins.length) { el.setAttribute(attr, '1'); return ins.length; }
    }
  }
  return 0;
}
"""



def focus_and_type(el, cont, display_ids, text):
    """Workday date boxes often hide the real <input> behind a display div, so a normal
    click fails. Focus the input directly; if that doesn't take, click its display."""
    page = el.page
    focused = False
    try:
        el.focus()
        focused = el.evaluate("e => document.activeElement === e")
    except Exception:
        pass
    if not focused:
        for did in display_ids:
            d = cont.locator(f'[data-automation-id="{did}"]')
            if d.count():
                try:
                    d.first.click(force=True, timeout=2000)
                    focused = True
                    break
                except Exception:
                    pass
    if not focused:
        try:
            el.click(force=True, timeout=2000)
        except Exception:
            cont.click(position={"x": 12, "y": 12}, force=True, timeout=2000)
    try:
        page.keyboard.press("Control+A")
        page.keyboard.press("Backspace")
    except Exception:
        pass
    page.keyboard.type(text, delay=60)
    time.sleep(0.2)


def set_date(box, auto_containers, label_pattern, value, name):
    """Fill a Workday date. Handles MM/YYYY month+year boxes and year-only boxes."""
    if not value:
        return
    if "?" in value:
        log("SKIP", name, f"'{value}' has ?? in profile.json")
        return
    m = re.fullmatch(r"\s*(\d{1,2})/(\d{4})\s*", value)
    y = re.fullmatch(r"\s*(\d{4})\s*", value)
    if not (m or y):
        log("SKIP", name, f"unrecognized date '{value}'")
        return
    month = m.group(1).zfill(2) if m else None
    year = m.group(2) if m else y.group(1)

    try:
        cont = None
        for aid in auto_containers:
            c = box.locator(f'[data-automation-id="{aid}"]')
            if c.count():
                cont = c.first
                break
        if cont is None:
            if box.evaluate(TAG_DATE_JS, [label_pattern, "data-wdfill-date"]):
                cont = box.locator("[data-wdfill-date]").first
        if cont is None:
            log("SKIP", name, "date field not found")
            return

        mon_in = cont.locator('[data-automation-id="dateSectionMonth-input"]')
        yr_in = cont.locator('[data-automation-id="dateSectionYear-input"]')
        ins = text_inputs(cont)

        if mon_in.count() and yr_in.count():
            mon_el, yr_el = mon_in.first, yr_in.first
        elif ins.count() >= 2:
            mon_el, yr_el = ins.nth(0), ins.nth(1)
        elif ins.count() == 1:
            mon_el, yr_el = None, ins.first
        else:
            log("SKIP", name, "no input inside date field")
            return

        MON_D = ["dateSectionMonth-display", "dateSectionMonth-input", "dateInputWrapper"]
        YR_D = ["dateSectionYear-display", "dateSectionYear-input"]

        # Separate month and year boxes
        if mon_el is not None:
            if month is None:
                if norm(yr_el.input_value()) == year:
                    log("ok", name)
                    return
                focus_and_type(yr_el, cont, YR_D, year)
                log("FILLED", name, "year only; add the month yourself")
                return
            if norm(mon_el.input_value()).zfill(2) == month and norm(yr_el.input_value()) == year:
                log("ok", name)
                return
            focus_and_type(mon_el, cont, MON_D, month + year)   # Workday jumps to the year by itself
            if norm(yr_el.input_value()) != year:
                focus_and_type(yr_el, cont, YR_D, year)
            ok = norm(mon_el.input_value()).zfill(2) == month and norm(yr_el.input_value()) == year
            log("FIXED" if ok else "CHECK", name, "" if ok else f"tried {month}/{year}, verify it")
            return

        # Single box ("MM/YYYY" mask, or "YYYY")
        want = f"{month}/{year}" if month else year
        cur = norm(yr_el.input_value())
        if cur == want or cur.replace(" ", "") == want:
            log("ok", name)
            return
        focus_and_type(yr_el, cont, YR_D + MON_D, (month + year) if month else year)
        try:
            yr_el.page.keyboard.press("Tab")
        except Exception:
            pass
        got = norm(yr_el.input_value()).replace(" ", "")
        ok = got == want or got.replace("/", "") == want.replace("/", "")
        log("FIXED" if ok else "CHECK", name, "" if ok else f"tried {want}, verify it")
    except Exception as e:
        log("SKIP", name, short_err(e))


# --------------------------------------------------------------------------- #
# Section structure: finding entries and Add buttons
# --------------------------------------------------------------------------- #

CLICK_ADD_JS = r"""
([title, stops]) => {
  document.querySelectorAll('[data-wdfill-add]').forEach(e => e.removeAttribute('data-wdfill-add'));
  const textEls = () => [...document.querySelectorAll('h1,h2,h3,h4,h5,h6,legend,[role="heading"],div,span,p,label')];
  const heads = textEls().filter(e => e.textContent.trim() === title);
  if (!heads.length) return 'nosection';
  const head = heads.find(e => ![...e.children].some(c => c.textContent.trim() === title)) || heads[heads.length - 1];
  const after = (a, b) => !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
  const buttons = [...document.querySelectorAll('button,[role="button"]')].filter(b =>
      (/^add\b/i.test(b.textContent.trim()) || /^add\b/i.test(b.getAttribute('aria-label') || '')) && b.textContent.trim().length < 40 && after(head, b));
  if (!buttons.length) return 'nobutton';
  const b = buttons[0];
  const stopEls = textEls().filter(e => stops.includes(e.textContent.trim()));
  if (stopEls.some(s => after(head, s) && after(s, b))) return 'nobutton';
  b.setAttribute('data-wdfill-add', '1');
  return 'ok';
}
"""

TAG_BOXES_JS = """
([anchorAttr, boxAttr, stops]) => {
  document.querySelectorAll(`[${boxAttr}]`).forEach(e => e.removeAttribute(boxAttr));
  const hasStop = (node) => [...node.querySelectorAll('h1,h2,h3,h4,h5,h6,legend,[role="heading"],div,span,p,label')]
      .some(e => stops.includes(e.textContent.trim()));
  const anchors = [...document.querySelectorAll(`[${anchorAttr}]`)];
  anchors.forEach(a => {
    let el = a;
    for (let k = 0; k < 40; k++) {
      const p = el.parentElement;
      if (!p || p === document.body) break;
      if (p.querySelectorAll(`[${anchorAttr}]`).length > 1) break;
      if (hasStop(p)) break;
      el = p;
    }
    el.setAttribute(boxAttr, a.getAttribute(anchorAttr));
  });
  return anchors.length;
}
"""


def section_has_add(page, title):
    return page.evaluate(CLICK_ADD_JS, [title, others(title)])


def click_add(page, title):
    status = section_has_add(page, title)
    if status != "ok":
        return status
    page.locator("[data-wdfill-add]").first.click()
    return "ok"


def wait_for_count(fn, target, timeout=6.0):
    end = time.time() + timeout
    while time.time() < end:
        if fn() >= target:
            return True
        time.sleep(0.25)
    return fn() >= target


def ensure_entries(page, title, count_fn, needed):
    """Click the section's Add / Add Another button until there are `needed` entries."""
    n = count_fn()
    while n < needed:
        status = click_add(page, title)
        if status == "nosection":
            return n
        if status != "ok":
            print(f"  SKIP   {title}: couldn't find its Add button, add the rest yourself")
            return n
        if not wait_for_count(count_fn, n + 1):
            print(f"  SKIP   {title}: clicked Add but no new entry appeared")
            return count_fn()
        n = count_fn()
    return n


def tag_boxes(page, anchors, anchor_attr, box_attr, title):
    page.evaluate(f"document.querySelectorAll('[{anchor_attr}]').forEach(e => e.removeAttribute('{anchor_attr}'))")
    for i in range(anchors.count()):
        anchors.nth(i).evaluate("(e, [a, v]) => e.setAttribute(a, v)", [anchor_attr, str(i)])
    page.evaluate(TAG_BOXES_JS, [anchor_attr, box_attr, others(title)])


# --------------------------------------------------------------------------- #
# Sections
# --------------------------------------------------------------------------- #

def fill_personal(page, p):
    fields = [
        (["legalNameSection_firstName"], r"^\s*(legal\s+)?first name|given name", p.get("first_name"), "First name"),
        (["legalNameSection_lastName"], r"^\s*(legal\s+)?last name|family name", p.get("last_name"), "Last name"),
        (["email"], r"^\s*email", p.get("email"), "Email"),
        (["phone-number"], r"^\s*phone number", p.get("phone"), "Phone"),
        (["addressSection_addressLine1"], r"^\s*address line 1", p.get("address_line_1"), "Address line 1"),
        (["addressSection_city"], r"^\s*city", p.get("city"), "City"),
        (["addressSection_postalCode"], r"postal code|zip", p.get("postal_code"), "Postal code"),
        (["linkedinQuestion", "linkedIn"], r"^\s*linked\s*in", p.get("linkedin"), "LinkedIn"),
    ]
    present = [(a, r, v, n) for a, r, v, n in fields if all_fields(page, a, r).count()]
    if not present:
        return
    print("\nPersonal info")
    for auto, rx, val, name in present:
        set_text(find_field(page, auto, rx), val, name)


WORK_ANCHOR = (["jobTitle"], r"^\s*job title")


def fill_work(page, jobs, bullet):
    count = lambda: all_fields(page, *WORK_ANCHOR).count()
    if count() == 0 and section_has_add(page, "Work Experience") == "nosection":
        return
    print("\nWork Experience")
    n = ensure_entries(page, "Work Experience", count, len(jobs))
    tag_boxes(page, all_fields(page, *WORK_ANCHOR), "data-wdfill-jt", "data-wdfill-work", "Work Experience")

    for i, job in enumerate(jobs[:n]):
        box = page.locator(f'[data-wdfill-work="{i}"]').first
        tag = f"#{i + 1} {job.get('company', '')}"
        print(f" {tag}")
        set_text(find_field(box, ["jobTitle"], r"^\s*job title"), job.get("title"), "Job title")
        set_text(find_field(box, ["company"], r"^\s*company"), job.get("company"), "Company")
        set_text(find_field(box, ["location"], r"^\s*location"), job.get("location"), "Location")
        set_checkbox(find_field(box, ["currentlyWorkHere"], r"currently work here"),
                     job.get("current", False), "I currently work here")
        set_date(box, ["formField-startDate"], r"^\s*from\b", job.get("from"), "From")
        if not job.get("current"):
            set_date(box, ["formField-endDate"], r"^\s*to\b", job.get("to"), "To")
        desc = job.get("description")
        if isinstance(desc, list):
            desc = "\n".join(bullet + d for d in desc)
        set_text(find_field(box, ["description"], r"role description|^\s*description|responsibilit"),
                 desc, "Role description")

    if n < len(jobs):
        print(f"  NOTE   only {n} of {len(jobs)} jobs have entries on the page")
    if n > len(jobs):
        print(f"  NOTE   the page has {n} work entries but profile.json has {len(jobs)}; "
              f"delete entries {len(jobs) + 1}-{n} yourself if you don't want them")


# ---- Education: search boxes ("prompts") and dropdowns -------------------- #

OPTION_SEL = ('[role="option"], [data-automation-id="promptOption"], '
              '[data-automation-id="menuItem"]')
PILL_SEL = ('[data-automation-id="selectedItem"], [data-automation-id="selectedItemList"] li, '
            '[data-automation-id="selectedItemList"] [role="listitem"]')

TAG_FIELD_JS = """
(root, [pattern, attr]) => {
  root.querySelectorAll(`[${attr}]`).forEach(e => e.removeAttribute(attr));
  const rx = new RegExp(pattern, 'i');
  const isCtl = (el) => el.querySelector('input:not([type=hidden]):not([type=checkbox]):not([type=file]), button[aria-haspopup], [role="combobox"]');
  const labels = [...root.querySelectorAll('label,legend,span,div,p')].filter(e =>
      !isCtl(e) && e.textContent.trim().length < 60 && rx.test(e.textContent.trim()));
  for (const lab of labels) {
    let el = lab;
    for (let k = 0; k < 6 && el; k++) {
      el = el.parentElement;
      if (!el) break;
      if (isCtl(el)) {
        if (el === root) {  // label and control sit directly in the entry: tag the control itself
          let sib = lab.nextElementSibling;
          while (sib && !(sib.matches('input,textarea,button,[role="combobox"]') || isCtl(sib))) sib = sib.nextElementSibling;
          if (!sib) return false;
          sib.setAttribute(attr, '1'); return true;
        }
        el.setAttribute(attr, '1'); return true;
      }
    }
  }
  return false;
}
"""


def field_container(box, auto_ids, label_pattern, attr):
    for aid in auto_ids:
        c = box.locator(f'[data-automation-id="{aid}"]')
        if c.count():
            return c.first
    if box.evaluate(TAG_FIELD_JS, [label_pattern, attr]):
        return box.locator(f"[{attr}]").first
    return None


def visible_options(page, timeout=4.0):
    """Wait for a popup list to show, then return [(locator, text), ...]."""
    end = time.time() + timeout
    while time.time() < end:
        opts = page.locator(OPTION_SEL)
        found = []
        for i in range(min(opts.count(), 300)):
            o = opts.nth(i)
            try:
                if o.is_visible():
                    found.append((o, norm(o.inner_text())))
            except Exception:
                pass
        if found:
            return found
        time.sleep(0.25)
    return []


def pick_option(options, pattern):
    rx = re.compile(pattern, re.I)
    for o, t in options:
        if t and rx.search(t):
            return o, t
    return None, None


def pills(cont):
    loc = cont.locator(PILL_SEL)
    out = []
    for i in range(loc.count()):
        try:
            out.append((loc.nth(i), norm(loc.nth(i).inner_text())))
        except Exception:
            pass
    return [(l, t) for l, t in out if t]


def select_prompt(page, cont, attempts, name):
    """Workday search box: type, press Enter, click the matching result.
    `attempts` is a list of {"search": text, "pick": regex}, tried in order."""
    # Already selected?
    current = pills(cont)
    for a in attempts:
        if any(re.search(a["pick"], t, re.I) for _, t in current):
            log("ok", name)
            return True
    # Wrong selection: remove it so ours replaces it
    for pill, _ in current:
        try:
            x = pill.locator('[data-automation-id="DELETE_charm"], [aria-label*="elete"], [aria-label*="emove"]')
            if x.count():
                x.first.click()
                time.sleep(0.3)
        except Exception:
            pass

    box_in = cont.locator('[data-automation-id="searchBox"]')
    inp = box_in.first if box_in.count() else text_inputs(cont).first
    for a in attempts:
        try:
            page.keyboard.press("Escape")
            type_into(inp, a["search"])
            inp.press("Enter")
            opt, text = pick_option(visible_options(page), a["pick"])
            if opt is not None:
                opt.click()
                time.sleep(0.5)
                page.keyboard.press("Escape")
                log("PICKED", name, text[:60])
                return True
        except Exception as e:
            log("SKIP", name, short_err(e))
            break
    try:
        type_into(inp, "")
        page.keyboard.press("Escape")
    except Exception:
        pass
    log("SKIP", name, "no matching option, pick it yourself")
    return False


def select_dropdown(page, cont, choices, name):
    """Workday dropdown button: open it and click the first option matching a choice."""
    btn = cont.locator('button[aria-haspopup="listbox"], [role="combobox"]').first
    current = norm(btn.inner_text()) or norm(btn.get_attribute("value") or "")
    for c in choices:
        if c.lower() in current.lower():
            log("ok", name)
            return True
    try:
        btn.click()
        opts = visible_options(page)
        for c in choices:
            opt, text = pick_option(opts, re.escape(c))
            if opt is None:
                # long lists: type to jump, then look again
                page.keyboard.type(c[:12], delay=30)
                opt, text = pick_option(visible_options(page, 1.5), re.escape(c))
            if opt is not None:
                opt.click()
                time.sleep(0.4)
                log("PICKED", name, text[:60])
                return True
        page.keyboard.press("Escape")
    except Exception as e:
        log("SKIP", name, short_err(e))
        return False
    log("SKIP", name, f"none of {choices} in the list, pick it yourself")
    return False


def set_choice(page, box, auto_ids, label_pattern, spec, name, text_fallback=None):
    """Fill a field that may be a search box, a dropdown, or plain text."""
    if not spec:
        return
    try:
        cont = field_container(box, auto_ids, label_pattern, "data-wdfill-fld")
        if cont is None:
            log("SKIP", name, "field not found")
            return
        is_prompt = cont.locator('[data-automation-id="searchBox"], [data-automation-id="multiselectInputContainer"], '
                                 'input[role="combobox"], input[aria-autocomplete]').count() > 0
        is_drop = cont.locator('button[aria-haspopup="listbox"]').count() > 0
        if is_drop and not is_prompt:
            choices = spec if isinstance(spec, list) and spec and isinstance(spec[0], str) else [text_fallback or ""]
            select_dropdown(page, cont, [c for c in choices if c], name)
        elif is_prompt:
            attempts = spec if isinstance(spec, list) and spec and isinstance(spec[0], dict) else \
                [{"search": c, "pick": re.escape(c)} for c in (spec if isinstance(spec, list) else [spec])]
            select_prompt(page, cont, attempts, name)
        else:
            plain = text_fallback
            if plain is None:
                first = spec[0] if isinstance(spec, list) else spec
                plain = first["search"] if isinstance(first, dict) else first
            is_input = cont.evaluate("e => ['INPUT', 'TEXTAREA'].includes(e.tagName)")
            set_text(cont if is_input else text_inputs(cont), plain, name)
    except Exception as e:
        log("SKIP", name, short_err(e))


EDU_ANCHOR = (["school", "schoolName", "formField-school"], r"^\s*(school|university|institution)")


def fill_education(page, schools):
    schools = [s for s in schools if not s.get("skip")]
    count = lambda: all_fields(page, *EDU_ANCHOR).count()
    if count() == 0 and section_has_add(page, "Education") == "nosection":
        return
    print("\nEducation")
    n = ensure_entries(page, "Education", count, len(schools))
    tag_boxes(page, all_fields(page, *EDU_ANCHOR), "data-wdfill-sc", "data-wdfill-edu", "Education")

    for i, s in enumerate(schools[:n]):
        box = page.locator(f'[data-wdfill-edu="{i}"]').first
        print(f" #{i + 1} {s.get('name', '')}")
        set_choice(page, box, ["formField-school"], r"^\s*(school|university|institution)",
                   s.get("school"), "School", text_fallback=s.get("name"))
        if s.get("school_name_if_not_listed"):
            set_text(find_field(box, ["schoolNameOther", "otherSchool"],
                                r"(other|not listed).*(school|name)|school name|name of (school|institution)"),
                     s["school_name_if_not_listed"], "School name", quiet_if_missing=True)
        set_choice(page, box, ["formField-degree"], r"^\s*degree", s.get("degree"), "Degree")
        set_choice(page, box, ["formField-fieldOfStudy"], r"field of study|major",
                   s.get("field_of_study"), "Field of study")
        set_text(find_field(box, ["gpa", "gradeAverage"], r"^\s*gpa|overall result|grade average"),
                 s.get("gpa"), "GPA", quiet_if_missing=True)
        set_date(box, ["formField-firstYearAttended", "formField-startDate"],
                 r"^\s*from\b|first year", s.get("from"), "From")
        set_date(box, ["formField-lastYearAttended", "formField-endDate"],
                 r"^\s*to\b|last year", s.get("to"), "To")

    if n > len(schools):
        print(f"  NOTE   the page has {n} education entries but profile.json has {len(schools)}")


WEB_ANCHOR = (["url"], r"^\s*url|^\s*website")


def fill_websites(page, urls):
    count = lambda: all_fields(page, *WEB_ANCHOR).count()
    title = next((t for t in ["Websites", "Website", "Web Sites"] if section_has_add(page, t) != "nosection"), None)
    if count() == 0 and title is None:
        return
    print("\nWebsites")
    n = ensure_entries(page, title or "Websites", count, len(urls))
    loc = all_fields(page, *WEB_ANCHOR)
    for i, u in enumerate(urls[:n]):
        set_text(loc.nth(i), u, f"Website #{i + 1}")


# --------------------------------------------------------------------------- #
# Main loop
# --------------------------------------------------------------------------- #

def fill_page(page, profile):
    page.set_default_timeout(4000)
    print(f"\nFilling: {page.title()[:70]}")
    for name, fn in [
        ("personal", lambda: fill_personal(page, profile.get("personal", {}))),
        ("work", lambda: fill_work(page, profile.get("work_experience", []), profile.get("bullet_prefix", "• "))),
        ("education", lambda: fill_education(page, profile.get("education", []))),
        ("websites", lambda: fill_websites(page, profile.get("websites", []))),
    ]:
        try:
            fn()
        except Exception as e:
            print(f"  ERROR  {name} section: {short_err(e)}")
    print("\nDone. Check the page, fill anything marked SKIP or YOU, then click Next in Workday.")


def active_page(ctx):
    pages = [p for p in ctx.pages if not p.is_closed()]
    return pages[-1] if pages else ctx.new_page()


def main():
    profile = json.loads(PROFILE_PATH.read_text(encoding="utf-8"))
    url = sys.argv[1] if len(sys.argv) > 1 else None

    with sync_playwright() as p:
        opts = dict(user_data_dir=str(BROWSER_DIR), headless=False, no_viewport=True)
        try:
            ctx = p.chromium.launch_persistent_context(channel="chrome", **opts)
        except Exception:
            ctx = p.chromium.launch_persistent_context(**opts)

        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        if url:
            page.goto(url)

        print("Workday autofill is running.")
        print("Sign in and open an application page in the browser window.")
        while True:
            try:
                cmd = input("\n[Enter] fill this page    [q] quit  > ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                break
            if cmd == "q":
                break
            fill_page(active_page(ctx), profile)

        ctx.close()


if __name__ == "__main__":
    main()
