# Spanish Localization Instructions (delta)

The family doctrine covers native flow, meaning, placeholders and the output
contract. This file adds the Spanish-specific rules.

## 1. Register and grammar

- Write idiomatic, contemporary neutral Spanish for an international audience.
- Use the formal `usted` register consistently unless a repository-local file
  explicitly changes it. Omit subject pronouns where Spanish naturally does and
  avoid repeating `su/sus` when the referent is already clear.
- Avoid regional slang, `vosotros`, and country-specific vocabulary. Prefer
  Spanish that reads naturally in both Spain and Latin America.
- Use Spanish capitalization: sentence case for headings and labels, except for
  proper names. Do not imitate English title case or dash-heavy constructions.
- Prefer concise active verbs and shorter sentences over noun-heavy or passive
  translations.

## 2. Numbers, dates, units

- Use a dot for thousands and a comma as the decimal separator: `1.000`, `1,5`,
  `10,5 %`.
- Write dates as `25 de noviembre de 2026` and times as `10:30`.
- Keep versions, IDs, ports and code unchanged (`1.6.0`, `v2`, `8080`).

## 3. Avoid literal calques

- `under the hood` -> `Tecnología`, `Aspectos técnicos`, or `Cómo funciona`
  (never `Bajo el capó`).
- `on your machine / device` -> `en su equipo`, `en su ordenador`, or
  `localmente` (never `en su máquina`).
- `bring your own [provider / AI / model]` -> `elija su proveedor`, `use su
  propio modelo`, or `con la IA que prefiera` (never `traiga su ...`).
- `lives in your system tray` -> `está disponible en el área de notificación`
  (never `vive en ...`).
- `one [hotkey / click] away` -> `con un atajo de teclado` or `a un clic`
  (never a literal distance metaphor).
- `text dump` -> `texto sin estructurar`, `información dispersa`;
  `human-gated` -> `solo tras su aprobación`; `reasons over data` ->
  `analiza sus datos` or `fundamenta sus recomendaciones en sus datos`.

## 4. Terminology

- Retain established technical terms where natural: `self-hosted`,
  `local-first`, `browser`, `desktop`, `web app`, `OCR`, `embeddings`, `API`,
  `Docker`, `markdown`, `streaming`, `hotkey`, `keyring`.
- Use the locale glossary for canonical UI terminology. Product names and
  brands always remain unchanged; descriptive `assistant` becomes `asistente`
  only outside product names.
