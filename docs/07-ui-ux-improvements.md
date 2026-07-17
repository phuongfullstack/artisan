# 07 — UI/UX Improvement Backlog

[← Running, Testing & Debugging](06-running-testing-debugging.md) · [Index](README.md)

An **evidence-based, actionable** list of improvements to Artisan's UI/UX and the tech debt behind it.
Every item cites code so you can judge it yourself. Items are ordered roughly by *value ÷ effort*.
Severity is about user/maintenance impact; effort is a rough size, not a promise.

> These are observations from a code read, not a mandate. Artisan is a mature, widely-used app — any
> change here should be incremental and backward-compatible (settings, `.alog` profiles, `.aset`
> presets, translations all have long tails of existing data).

---

## Quick triage

| # | Improvement | Severity | Effort | Type |
|---|-------------|----------|--------|------|
| 1 | Centralize colors into design tokens | High | M | Tech debt / theming |
| 2 | De-duplicate the 10 event-button rows & LCD styling | Medium | S–M | Tech debt |
| 3 | Live language switching (no restart) | High (UX) | M | UX |
| 4 | Fix the Qt-Designer translation gap | Medium | S | i18n correctness |
| 5 | Toggle menu/toolbar actions instead of full rebuild | Low–Med | S | Perf / correctness |
| 6 | Accessibility pass (labels, focus order, keyboard nav) | Medium | M | Accessibility |
| 7 | Responsive/scalable dialog sizing | Medium | M | UX (hi-DPI) |
| 8 | Extract dialogs out of the `main.py` / `canvas.py` god objects | High | L | Architecture |
| 9 | Consolidate dark-mode handling for the matplotlib canvas | Medium | M | Tech debt |

---

## 1. Centralize colors into design tokens

**Problem.** Colors are hard-coded hex literals scattered across
[`event_button_style.py`](../src/artisanlib/event_button_style.py),
[`slider_style.py`](../src/artisanlib/slider_style.py), inline LCD stylesheets
([`main.py:3417`](../src/artisanlib/main.py#L3417)), and one-off constants
(`dark_blue='#3979ae'` [`main.py:240`](../src/artisanlib/main.py#L240)). Changing a theme means editing
many files, and light/dark can drift apart.

**Direction.** Introduce a single palette/token module (or extend `qmc.palette`) that every stylesheet
reads from, with explicit light/dark variants. Generate QSS from tokens rather than embedding hex.

**Payoff.** One source of truth for color; new themes become data, not code; fewer dark-mode regressions.

---

## 2. De-duplicate repeated layout code

**Problem.** Ten near-identical `e1..e10buttonbarLayout` blocks
([`main.py:3643`–3711](../src/artisanlib/main.py#L3643)) and per-line LCD stylesheet assignments
([`:3417`](../src/artisanlib/main.py#L3417)) are copy-paste.

**Direction.** Replace with a loop/factory (`for i in range(1, 11): build_event_row(i)`). Low risk,
immediately shrinks `main.py` and removes a class of "changed 9 of 10" bugs.

**Payoff.** Less code, fewer inconsistencies, easier to change the number of rows.

---

## 3. Live language switching (no restart)

**Problem.** `changelocale()` ([`main.py:25850`](../src/artisanlib/main.py#L25850)) forces an app
restart to change language — poor UX.

**Direction.** Qt supports live retranslation: install the new `QTranslator`, then handle
`changeEvent(QEvent.LanguageChange)` and call a `retranslateUi()` that re-sets user-visible strings.
This is a large but mechanical change (many strings are set imperatively), and it dovetails with #4.

**Payoff.** Instant language change; also forces a cleaner separation of "set text" from "build widget".

---

## 4. Fix the Qt-Designer translation gap

**Problem.** The five generated dialogs bypass Qt's translation flow — `SetupWidget.py` has
`retranslateUi(): pass` and text is hard-set in `setupUi` (e.g. `MeasureDialog.py` `setText("Duration")`).
Translation is redone by hand in Python, which is easy to miss and wastes the `.ts` pipeline.

**Direction.** Author the `.ui` files with translatable strings and let `pyuic6` generate a real
`retranslateUi`; drop the manual re-labeling. Verify with a non-English locale that the Designer dialogs
translate. (Check the `pyuic6` invocation in `build-derived` isn't passing a flag that strips tr().)

**Payoff.** Correct, complete translations for those dialogs with less code; prerequisite for #3.

---

## 5. Toggle actions instead of rebuilding the menu bar

**Problem.** `set_menu(ui_mode)` calls `menuBar().clear()` and reassembles every menu on each UI-mode
change ([`main.py:4542`–4567](../src/artisanlib/main.py#L4542)).

**Direction.** Build the menu once; on mode change, `setVisible()`/`setEnabled()` the affected
`QAction`s/menus. Avoids re-creating actions and losing transient state.

**Payoff.** Simpler, faster mode switches; fewer subtle "action lost its state" bugs.

---

## 6. Accessibility pass

**Problem.** `.ui` files carry empty `setAccessibleDescription("")`; many widgets use
`FocusPolicy.NoFocus`, hurting screen-reader support and keyboard navigation.

**Direction.** Add accessible names/descriptions to key controls (LCDs, event buttons, sliders), define
a sensible tab order, and audit `NoFocus` usage. Start with the main window's primary controls.

**Payoff.** Usable by more roasters (including in noisy/hands-busy roasting environments where keyboard
control matters).

---

## 7. Responsive / scalable dialog sizing

**Problem.** Fixed pixel sizes are common — `MeasureDialog` `resize(466,140)`, `BlendDialog`
`resize(563,257)`, LCD digit width computed from a fixed `x=16` px
([`main.py:7749`](../src/artisanlib/main.py#L7749)). On hi-DPI / different font scales this can clip.

**Direction.** Prefer layout-driven sizing (`sizeHint`, stretch factors) and font-metric-based widths
over hard-coded pixels; test at 125%/150%/200% scaling.

**Payoff.** Correct rendering across displays and font sizes.

---

## 8. Extract dialogs from the god objects

**Problem.** `main.py` is 28,469 lines for one `ApplicationWindow`, `canvas.py` ~20k for one
`tgraphcanvas`; several dialogs are 4–6k lines each with UI + business logic + I/O interleaved. Hard to
test, review, and extend.

**Direction.** This is a long game: incrementally lift cohesive dialogs/features into their own modules
with a narrow interface to `aw`/`aw.qmc`, and add unit tests as you go (the smoke test's Qt-mocking
approach in `test/smoke/test_main_smoke.py` shows how). Don't attempt a big-bang rewrite.

**Payoff.** Testability and reviewability; smaller blast radius per change.

---

## 9. Consolidate matplotlib dark-mode handling

**Problem.** Dark-mode canvas handling is spread across many `if darkmode:` branches
([`main.py:6393`, `6514`, `6552`, `790–807`](../src/artisanlib/main.py#L6393)); git history shows a long
stream of dark-mode fix commits — a sign of recurring regressions.

**Direction.** Route all canvas colors through one `apply_canvas_theme(darkmode)` that sets matplotlib
rcParams/artist colors from the tokens in #1, called from a single `colorSchemeChanged` handler.

**Payoff.** Fewer dark-mode regressions; one place to reason about canvas appearance.

---

## Suggested sequencing

```mermaid
flowchart LR
    T1["#1 color tokens"] --> T9["#9 canvas dark-mode"]
    T1 --> T2["#2 de-dup layout"]
    T4["#4 Designer i18n"] --> T3["#3 live language"]
    T5["#5 menu toggle"]
    T6["#6 a11y"]
    T7["#7 responsive"]
    T8["#8 extract dialogs (ongoing)"]
```

Start with **#1** (unlocks #2 and #9) and **#4** (unlocks #3) — they're the highest leverage and lowest
risk. **#8** is the backdrop everything else benefits from; treat it as a habit ("leave each file you
touch a little smaller"), not a project.

---

[← Back to index](README.md)
