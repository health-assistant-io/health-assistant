# Russian (ru) locale guidance

- Register: polite «вы» (lowercase) for user-facing text; no «Вы» unless the
  English source is a formal letter.
- Medical UI terminology: examination → «осмотр»; biomarker → «биомаркер»;
  health journey → «маршрут здоровья» (не оставлять английское «health journey»); medication →
  «лекарство/препарат» (catalog contexts → «препарат»); reminder →
  «напоминание»; passkey → «ключ доступа»; slug → «символьный код»; push
  notifications → «push-уведомления» (в едином стиле через дефис); alert → «оповещение»; allergy → «аллергия»; vaccine →
  «вакцина»; catalog → «каталог»; dashboard → «дашборд»; settings →
  «настройки»; upload → «загрузить»; review card → «карточка проверки»;
  persona (поведенческий пресет ассистента) → «персона» (падежи: персона,
  персоны, персону — не «аватар» и не «персонаж»; «аватар» оставлять только
  для картинки-аватара, ключи avatar_*); tenant → «организация» или «тенант»
  по контексту (никогда не «арендатор»); metadata → «метаданные» (слитно).
- Keep untranslated: product names (Health Assistant, Neuronection), standard
  abbreviations (LOINC, SNOMED CT, ICD-10, FHIR, OCR, API), units (mg/dL,
  mmol/L, bpm) and anything inside `{{ }}` interpolation or `<tags>`.
- Plurals: Russian uses one/few/many/other — `_one` = 1, 21, 31… («1 запись»),
  `_few` = 2–4 («2 записи»), `_many` = 5–20, 0 («5 записей»), `_other` =
  fractional. Keep the `{{count}}` placeholder in every plural variant.
- Dates/times inside strings stay as placeholders; never hardcode a format.
- Typography: use «ёлочки» quotes for quoted UI labels only when the source
  uses quotes; prefer the colon form otherwise. Em dash — with spaces.
- Buttons and menu items: imperative infinitive («Сохранить», «Добавить»),
  matching the tone of the existing locales.
