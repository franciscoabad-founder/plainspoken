---
version: alpha
name: Plainspoken
description: Local-first voice dictation and AI meeting notes for Windows — the pivot point where your voice becomes text. Technical, honest, workshop-made. Warm paper base, one deliberate burnt-copper accent, never the generic indigo "AI product" look.
colors:
  paper: "#F4EEE2"
  paper-raised: "#FBF7EE"
  paper-sunken: "#EAE2D2"
  ink-1: "#1B1712"
  ink-2: "#4A4238"
  ink-3: "#6F6659"
  ink-4: "#B3A891"
  border: "#DDD4C2"
  border-strong: "#C4B8A0"
  accent: "#A6501C"
  accent-hover: "#8C4116"
  accent-active: "#752F0F"
  accent-soft: "#F1DDC9"
  accent-soft-strong: "#E7C7A5"
  accent-ink: "#5C2A0D"
  success: "#4B6B4A"
  success-soft: "#DDE6D5"
  warning: "#A47A1F"
  warning-soft: "#F0E4C0"
  danger: "#A23C2E"
  danger-soft: "#F3DCD5"
  rec: "#A23C2E"
  rec-soft: "#F3DCD5"
typography:
  display-1:
    fontFamily: Instrument Serif
    fontSize: 4.5rem
    fontWeight: 400
    lineHeight: 1.1
    letterSpacing: -0.01em
  display-2:
    fontFamily: Instrument Serif
    fontSize: 3rem
    fontWeight: 400
    lineHeight: 1.1
    letterSpacing: -0.01em
  h1:
    fontFamily: Public Sans
    fontSize: 1.75rem
    fontWeight: 600
    lineHeight: 1.3
  h2:
    fontFamily: Public Sans
    fontSize: 1.375rem
    fontWeight: 600
    lineHeight: 1.3
  h3:
    fontFamily: Public Sans
    fontSize: 1.0625rem
    fontWeight: 600
    lineHeight: 1.3
  body:
    fontFamily: Public Sans
    fontSize: 0.9375rem
    fontWeight: 400
    lineHeight: 1.5
  body-sm:
    fontFamily: Public Sans
    fontSize: 0.8125rem
    fontWeight: 400
    lineHeight: 1.5
  eyebrow:
    fontFamily: Public Sans
    fontSize: 0.6875rem
    fontWeight: 600
    lineHeight: 1.3
    letterSpacing: 0.1em
  mono:
    fontFamily: Fragment Mono
    fontSize: 0.8125rem
    fontWeight: 400
    lineHeight: 1.5
rounded:
  sm: 4px
  md: 8px
  lg: 12px
  pill: 999px
spacing:
  "1": 4px
  "2": 6px
  "3": 8px
  "4": 12px
  "5": 16px
  "6": 20px
  "7": 24px
  "8": 32px
  "9": 40px
  "10": 56px
  "11": 72px
components:
  button-primary:
    background: accent
    background-hover: accent-hover
    background-active: accent-active
    text: text-on-accent
    radius: md
  button-secondary:
    border: border
    text: ink-1
    background-hover: paper-sunken
    radius: md
  card:
    background: paper-raised
    border: border
    radius: lg
    shadow: shadow-sm
  input:
    background: paper-raised
    border: border
    border-focus: accent
    radius: sm
  modal:
    background: paper-raised
    overlay: surface-overlay
    shadow: shadow-modal
    radius: lg
  status-pill-live:
    background: rec-soft
    text: rec
    radius: pill
  mono-chip:
    background: paper-sunken
    text: ink-2
    fontFamily: mono
    radius: sm
---

## Overview

Plainspoken is local-first voice dictation and AI meeting notes for Windows, built by a solo developer and used daily in production. The name is a fulcrum: the support point where a small effort (speaking) turns into a large effect (a finished transcript, a meeting summary) — lean on that framing in copy rather than treating the name as arbitrary. Two core jobs: push-to-talk dictation anywhere on the PC (Ctrl+Alt), and Granola-style live meeting notes that turn a transcript into a minuta (summary). Everything runs on-device by default — local Whisper (faster-whisper) for transcription, local Ollama for LLM cleanup/summary — with optional cloud fallback (Groq, Anthropic, OpenAI) for people without a GPU.

The competitor in this space, Wispr Flow, reads as cream-and-black, serif-headline, venture-funded polish. Plainspoken should feel **technical, honest, and a little workshop-made** — a tool a serious developer built for themself first, not a SaaS pitch. It needs to hold dense, technical content (long transcripts, config tables, STT/LLM provider names) without losing warmth. No emoji. Sentence case throughout, except small-caps eyebrow labels with wide tracking. Copy explains *why*, briefly, rather than selling — "Por default todo corre local (GPU + Ollama), sin salir de esta PC," not marketing language.

## Colors

Warm cream paper (`paper`), never pure white or dark-by-default. Cards sit on a slightly lighter warm surface (`paper-raised`); a sunken tone (`paper-sunken`) marks selected/active rows and mono technical chips. Text uses four ink steps (`ink-1` primary down to `ink-4` faint) instead of pure black/gray — keeps everything in the same warm family. `ink-3` was darkened from the original `#8A8072` to `#6F6659` after implementation (2026-08-24) — the original measured ~3.66:1 against `paper-raised`, failing WCAG AA for the body-sized text (stat labels, timestamps) it's used on; `#6F6659` measures ~5.28:1. `ink-4` is unchanged and stays decorative-only, not for body text.

One accent only: **burnt copper** (`accent`), used sparingly for primary actions, links, and technical highlights — never as a background wash. It was chosen over a teal alternative specifically to avoid both Wispr Flow's cream+black look and the generic indigo/violet "AI product" palette every competitor converges on.

Semantic colors (`success`, `warning`, `danger`) are muted and earthy, each with a soft background variant for status pills and banners — not saturated SaaS green/red. `rec`/`rec-soft` is a dedicated pair for the one truly urgent state (live recording), reusing the `danger` hue but named separately so it never gets refactored away by accident.

## Typography

Three families, strict roles, never mixed:
- **Instrument Serif** (`display-1`, `display-2`) — large headlines only: Home, section titles. Never body text or form labels.
- **Public Sans** — everything else in the UI: headings (`h1`–`h3`), body copy, the small-caps `eyebrow` label style.
- **Fragment Mono** (`mono`) — exclusively for technical tokens: model names, hotkeys, file paths, provider IDs. Reads as literal/copyable at a glance the moment it appears.

All three are Google Fonts substitutions (no font files existed in the source app, which used Tailwind system-font defaults). If Plainspoken licenses real fonts later, swap `tokens/fonts.css` and keep the family *roles* identical.

## Layout

Fixed left sidebar (208px) for primary nav; main content scrolls independently. Dense information (transcripts, settings grids) uses the small end of the spacing scale (`spacing.1`–`spacing.5`); page margins and section gaps use the large end (`spacing.8`–`spacing.11`). The meeting-notes window pins the live transcript to the bottom of the window (Granola pattern) while the editable notes area above it scrolls — this is a deliberate, load-bearing layout decision, not incidental.

## Elevation & Depth

Borders do almost all the separating work (1px, `border`, warm gray-tan) — cards have a border and flat fill, no drop shadow by default (`shadow-sm` exists but is used sparingly). Shadow is reserved for the one truly elevated surface: modals (`shadow-modal`). This restraint is the clearest single signal that the product reads "workshop tool," not "consumer SaaS." Overlay/scrim (`surface-overlay`) is the only translucency in the system — used once, for the modal backdrop, no blur.

## Shapes

Modest corner radii (`rounded.sm` 4px through `rounded.lg` 12px) — crisper than typical consumer SaaS, never decorative. `rounded.pill` (999px) is reserved for true pills only: status badges, the live-recording chip, toggle tracks. Nothing else should read as "rounded for roundness's sake."

## Components

Primitive set sized to what the app's screens actually need — no speculative components:
- **Core**: Button (primary = solid `accent`; secondary = bordered, hover tints toward `paper-sunken`), IconButton, Badge.
- **Forms**: Input, Textarea, Select, Checkbox, Toggle — border-first, focus ring uses `accent` (see `focus-ring` token: two-layer ring, paper gap then accent).
- **Feedback**: StatusPill (idle/live/saved states), Modal.
- **Navigation**: SidebarNav.
- **Data**: StatCard, ListRow, MonoChip (the technical-token treatment — background `paper-sunken`, text `mono`).
- **Brand**: Waveform — a small multi-bar motif, static (idle) or gently pulsing (live), standing in for "you speak, it gets written." The *one* place Plainspoken gets to look like itself. Never substitute a literal microphone glyph where a brand moment calls for the waveform instead.

Hover states darken (buttons) or tint toward `accent-soft`/`paper-sunken` (nav items, list rows) — never lighten. Press states reuse the darker fill; no scale/shrink transforms — this is a keyboard-and-mouse productivity tool, not touch-first. Motion is minimal and utilitarian: a ~160ms ease-out fade+slide for appearing content (modals, banners — see `ds-fade-in`), a ~0.9–1.1s opacity pulse for anything live (`ds-rec-pulse`). No bounce, no spring, no decorative motion.

## Do's and Don'ts

**Do:**
- Use the waveform motif for any "brand moment" — empty states, loading, the wordmark pairing.
- Keep mono strictly for copyable/technical values (model names, hotkeys, paths, provider IDs) so it stays meaningful.
- Let borders carry hierarchy before reaching for shadow.
- Write copy that explains *why*, briefly, in the same plain register as the existing Spanish UI copy.

**Don't:**
- Don't use a literal microphone icon for brand moments — that's what every other dictation product does.
- Don't introduce gradients, photography, hand-drawn illustration, or decorative background pattern. Flat color only.
- Don't use the generic indigo/violet "AI product" palette, or clone Wispr Flow's cream+black serif-headline look — the whole point of burnt copper + this type trio is to be neither.
- Don't use pill radius outside true pills (badges, chips, toggles) — it reads as decorative elsewhere.
- Don't use emoji anywhere in the UI; Font Awesome icons carry visual meaning, text stays plain.
