# Workday Autofill

A desktop assistant that fills out Workday job applications from your saved resume data. Paste a job link, sign in, and each application page fills itself. You review every page and click Submit yourself.

![Apply tab](docs/apply-tab.png)

## Why

Every company's Workday site asks for the same work history, education and links, page by page, and its resume parsing often gets them wrong. This tool types it all in from one profile, fixes entries the parser got wrong, and tells you exactly what's left for you to do.

## What it does

- **Fills each page automatically** as Workday loads it (My Information, My Experience), or on demand with **Fill this page**
- **Adds entries as needed:** clicks *Add Another* until every job, school and website has an entry
- **Replaces wrong values:** fills empty fields, fixes fields that don't match your profile, and leaves correct ones alone
- **Handles Workday's tricky widgets:** hidden MM/YYYY and YYYY date boxes, search-box pickers (school, field of study) and dropdowns (degree), using fallback choices tried in order
- **Never guesses:** anything it can't find or match is left blank and flagged in orange in the log
- **Never clicks** Save and Continue or Submit, and leaves file uploads to you
- **Edit your info in forms** on the My Info tab, with date-format checks

![My Info tab](docs/my-info-tab.png)

## How it works

- **Playwright** drives a real Chrome window with its own saved profile, so you sign in to each company's Workday once.
- Fields are found by Workday's `data-automation-id` attributes first, then by visible label text, so it works across companies' differently configured sites.
- Repeating sections (Work Experience 1, 2, 3…) are scoped to their own containers before filling, so values never land in the wrong entry.
- A background thread owns the browser; the **PySide6** window stays responsive and shows a color-coded log.

## Setup (Windows)

1. Install [Python 3](https://www.python.org/downloads/).
2. Download this repo and double-click **`Workday Autofill.bat`**. The first run installs the requirements (about a minute) and creates `profile.json` from the example.
3. Open the **My Info** tab, replace the sample data with yours, and click **Save my info**.

The `.bat` uses `py -3.14`. If you have a different Python version, edit that number in the file.

Manual setup on any OS:

```
pip install -r requirements.txt
python -m playwright install chromium
python app.py
```

## Use

1. Paste a Workday job link and click **Open**.
2. Sign in and start the application.
3. Each page fills as it loads. Check it, do anything flagged in orange, and click **Save and Continue** yourself.

A command-line version is also included: `python workday_fill.py "<job link>"`, then press Enter to fill each page.

## Privacy

Your data stays on your computer. `profile.json` (your info) and `browser_profile/` (your saved logins) are in `.gitignore` and are never uploaded.

## Files

| File | Purpose |
|---|---|
| `app.py` | Desktop app (PySide6) |
| `workday_fill.py` | Field detection and filling (Playwright) |
| `profile.example.json` | Sample profile, copied to `profile.json` on first run |
| `Workday Autofill.bat` | One-click launcher for Windows |
