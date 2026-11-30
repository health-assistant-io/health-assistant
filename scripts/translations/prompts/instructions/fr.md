# French Localization Instructions (delta)

The family doctrine covers native flow, meaning, placeholders and the output
contract. This file adds the French-specific rules.

## 1. Register and grammar

- Write natural, contemporary French that reads as original French copy.
- Use the formal `vous` register consistently unless a repository-local file
  explicitly selects `tu`. Avoid unnecessary repetition of `vous` and `votre`.
- Keep the tone confident, direct, and approachable. Avoid bureaucratic
  phrasing and overly literal English-style noun compounds.
- Prefer direct verbs and short, readable sentences. Freely split or reorder a
  long English sentence when French rhythm requires it.
- Use inclusive wording only where it is natural and does not make the UI copy
  longer or less clear.

## 2. Numbers, dates, units

- Use a space (or a narrow no-break space) for thousands and a comma as the
  decimal separator: `1 000`, `1,5`, `10,5 %`.
- Write dates as `25 novembre 2026` and times as `10 h 30` or `10:30`.
- Keep versions, IDs, ports and code unchanged (`1.6.0`, `v2`, `8080`).

## 3. Typography and punctuation

- Use sentence case rather than English title case; follow standard French
  typography, including a narrow no-break space before `!`, `?`, `;` and `:`
  where the renderer supports it.
- Use French quotation marks (« … ») and keep keyboard shortcuts, arrows and
  middle dots verbatim.

## 4. Avoid literal calques

- `under the hood` -> `Aspects techniques`, `Technologie`, or `Comment ça
  marche` (never `Sous le capot`).
- `on your machine / device` -> `sur votre ordinateur`, `sur votre appareil`,
  or `en local` (never `sur votre machine`).
- `bring your own [provider / AI / model]` -> `choisissez votre fournisseur`,
  `utilisez votre propre modèle`, or `avec l'IA de votre choix` (never a literal
  `apportez votre ...`).
- `lives in your system tray` -> `est disponible dans la zone de notification`
  (never `vit dans ...`).
- `one [hotkey / click] away` -> `accessible par raccourci clavier` or `en un
  clic`; `text dump` -> `texte non structuré`; `human-gated` -> `après votre
  validation`; `reasons over data` -> `analyse vos données`.

## 5. Terminology

- Retain established technical terms where natural: `self-hosted`,
  `local-first`, `browser`, `desktop`, `web app`, `OCR`, `embeddings`, `API`,
  `Docker`, `markdown`, `streaming`, `hotkey`, `keyring`.
- Use the locale glossary for canonical UI terminology. Product names and
  brands remain unchanged; translate descriptive `assistant` only outside
  product names.
