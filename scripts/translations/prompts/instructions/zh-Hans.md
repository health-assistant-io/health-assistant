# Simplified Chinese Localization Instructions (`zh-Hans`)

This is a delta on the family doctrine. It overrides the global defaults for
Simplified Chinese.

## 1. Variant and script

- Use **Simplified Chinese (`zh-Hans`)**, mainland standard written Mandarin.
- Do not use Traditional characters, except in a proper name that exists only
  in Traditional; never mix scripts in one dictionary.
- Do not use Cantonese colloquialisms or Taiwanese/Hong Kong vocabulary.
- The target is written Chinese, not a transliteration of English.

## 2. Register

- Use 您 consistently in user-facing copy. Never alternate 你/您.
- Imperative UI labels and buttons may omit the pronoun entirely
  (`保存`, not `请您保存`).
- Keep the tone confident, direct and friendly; avoid bureaucratic padding
  (`进行……操作`, `对……进行处理`) when a verb says it directly.

## 3. Typography

- Put a half-width space between Chinese and Latin words or numbers:
  `使用 Docker 部署`, `共有 3 个文件`.
- Use full-width punctuation in prose: `，。、：；！？` and `“”` for quotes,
  `《》` for titles. No space before a full-width mark.
- Use half-width punctuation inside code, paths, URLs, placeholders and
  version numbers (`1.6.0`, `{{count}}`, `https://example.com`).
- Keep one space between a Latin-digit number and its measure word
  (`3 个文件`), but do not insert a space when the number is written in Chinese
  characters (`三个文件`).
- Use `……` for an ellipsis, not three ASCII dots, in prose.

## 4. Grammar and sentence shape

- Chinese has no plural inflection and no articles; do not invent `一个`/`一些`
  where the source does not need it.
- Avoid stacked `的` and translated English relative clauses; split the
  sentence and use a verb or a shorter modifier.
- Use the right measure word: 个 (general), 项 (items/features), 条 (rules/
  messages), 次 (times), 位 (people).
- Prefer active, short sentences. Do not mirror English `which/that` chains.
- For UI actions, use the verb-first form (`下载`, `删除`, `保存更改`).

## 5. Calques to avoid

- `under the hood` → 技术细节 / 工作原理 (never 引擎盖下).
- `one click away` → 一键直达 / 只需一次点击 (never 一次点击之外).
- `bring your own [provider/model]` → 使用自己的 / 自选 (never 自带).
- `on your machine` → 在你的电脑上 / 本地 (never 在你的机器上).
- `lives in your system tray` → 常驻系统托盘 (never 住在系统托盘).
- `deep profile` → 详细资料 / 完整资料 (never 深度资料).
- `text dump` → 无结构的文本 / 原始文本 (never 文本转储).
- `human-gated` → 须经你确认 / 需人工确认 (never 人类门控).
- `reasons over data` → 基于数据分析 (never 在数据上推理).
- `where the family stands` → 项目进展 / 版本状态 (never 家族所在之处).

## 6. Terminology

- Keep `API`, `Docker`, `OCR`, `Markdown`, `GitHub`, `OpenAI`, `Whisper`,
  `LangChain` and all product names unchanged.
- `token` stays `token` when it means model context; use 令牌 for
  authentication tokens.
- `prompt` → 提示词; `model` → 模型; `provider` → 提供商; `endpoint` → 接口端点;
  `assistant` → 助手 only outside product names.
- `self-hosted` → 自托管; `local-first` → 本地优先; `open source` → 开源;
  `workflow` → 工作流; `dashboard` → 仪表盘; `embedding` → 嵌入向量.
- Prefer the established Chinese term over an English word in prose; keep the
  English term only where the glossary says so or where it is a product name.

## 7. Numbers, dates, units, currency

- Use Arabic numerals: `2026年11月25日`, `10:30`, `3 个文件`.
- Use a comma for thousands and a dot for decimals: `1,000`, `1.5`.
- Keep the source currency and unit unless the copy explicitly localizes them;
  do not invent a conversion.
- Keep machine values (versions, IDs, ports, code, URLs) unchanged.

## 8. Length and layout

- Chinese is usually shorter than English; do not pad it with English glosses
  in parentheses.
- Do not add a space before full-width punctuation.
- Keep button labels short: prefer two to four characters where the meaning
  allows.
- Do not break a placeholder or a Latin term across a line.

## 9. Output

- Return UTF-8 JSON strings, no ASCII escaping.
- Do not put spaces inside placeholders.
- No commentary, no Markdown fences, no English explanation.
