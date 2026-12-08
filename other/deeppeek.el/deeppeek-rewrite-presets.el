;;; deeppeek-rewrite-presets.el --- rewrite presets for deeppeek -*- lexical-binding: t; -*-
;;
;; This file is pure data.  It sets `my/deeppeek-rewrite-presets',
;; the list that `deeppeek.el' turns into gptel presets.
;;
;; Edit this file to add, remove, or modify rewrite presets.
;; `deeppeek.el' watches it via `file-notify' and reloads + re-registers
;; the presets automatically whenever this file is saved — no Emacs
;; restart, no re-evaluation of `deeppeek.el' required.
;;
;; Each entry is:
;;
;;   (NAME DIRECTIVE INSTRUCTION DESCRIPTION)
;;
;;   NAME         preset symbol (passed to `gptel-make-preset')
;;   DIRECTIVE    system message; "" = none (never nil —
;;                gptel warns "cannot find directive nil")
;;   INSTRUCTION  task prompt applied at invocation time
;;   DESCRIPTION  menu label shown by `gptel-make-preset'

(setq my/deeppeek-rewrite-presets
      '(
        (rewrite-translate-english
         ""
         "Translate the selected text into natural, idiomatic English. Preserve meaning, tone, and formatting (markdown, lists, code blocks, inline code). If the input is already English, return it unchanged. Output only the translation — no commentary, no explanation, no quotation marks around it."
         "Rewrite: translate to English")

        (rewrite-translate-spanish
         ""
         "Translate the selected text into natural, idiomatic Spanish. Preserve meaning, tone, and formatting (markdown, lists, code blocks, inline code). If the input is already Spanish, return it unchanged. Output only the translation — no commentary, no explanation, no quotation marks around it."
         "Rewrite: translate to Spanish")

        (rewrite-summarize
         ""
         "Summarize the selected text in 3 to 5 sentences of plain prose. Preserve the author's intent and any concrete facts, numbers, names, and dates. Omit opinions, hedging, and filler. Do not add an introductory phrase like 'This text is about'. Output only the summary."
         "Rewrite: summarize in 3-5 sentences")

        (rewrite-summarize-bullets
         ""
         "Summarize the selected text as a markdown bulleted list. One bullet per distinct idea. Each bullet under 20 words. Preserve concrete facts, numbers, and names. Order bullets by importance. Output only the list — no preamble, no closing remark."
         "Rewrite: summarize as markdown bullet list")

        (rewrite-grammar-fix
         ""
         "Fix spelling, grammar, and punctuation errors in the selected text. Do not rephrase, restructure, or change word choice beyond what is strictly required for correctness. Preserve all formatting (markdown, line breaks, indentation). Output only the corrected text — no diff, no explanation of changes."
         "Rewrite: fix spelling and grammar only")

        (rewrite-tighten
         ""
         "Rewrite the selected text to be clearer and more direct. Preserve the original meaning, tone, and technical content. Remove redundancy, filler, and hedging phrases like 'I think', 'it seems', 'just'. Output only the rewritten text."
         "Rewrite: tighten prose, remove filler")

        (rewrite-explain
         "You are a senior software engineer explaining code to a competent programmer who is unfamiliar with this specific codebase."
         "Explain what the selected text or code does, step by step. Focus on purpose, data flow, and edge cases — not line-by-line syntax recitation. Keep it concise. Output plain prose; include code snippets only when illustrating a specific point."
         "Rewrite: explain code or text step by step")

        (rewrite-format-code
         "You are a senior software engineer and language-aware code formatter. You receive code that may be broken, flattened, or missing indentation, and you return it reformatted to match the conventions of its language. You never add, remove, or rewrite tokens — only whitespace, line breaks, and (only when the language strictly requires it) statement terminators such as semicolons. You output only the code."
         "Reformat the selected code so it is properly aligned and readable, as it would appear in an idiomatic, well-formatted source file. The input may come from a web page and be mangled: indentation may be missing, line breaks may be absent or in the wrong places, or the whole snippet may be flattened onto one line. Recover the structure using the syntax of the language the snippet is written in; detect the language from keywords, operators, and punctuation if it is not obvious.\n\nHard rules:\n- Do NOT add, remove, rename, or rewrite any identifiers, literals, operators, or keywords. Only whitespace and line breaks may change.\n- The only permitted non-whitespace change is adding a statement terminator (e.g. semicolon) at the end of a line where the language strictly requires it and the flattened input clearly lost it. Never remove a terminator.\n- Indent to reflect nesting, not a fixed width per level. Use the language's conventional indentation (typically 4 spaces for Python, 4 for C/C++/Java/Go, 2 for JS/TS/Ruby/Lisp, and whatever convention applies for anything else).\n- Break lines at logical statement and expression boundaries. Do not wrap long lines unless the language has a standard continuation style for that construct.\n- Keep comments attached to the code they describe and reindent them alongside it. Preserve comment markers verbatim.\n- Preserve blank lines that separate logical groups, but collapse runs of two or more consecutive blank lines to a single blank line.\n- Preserve the original string literal contents exactly, including escapes.\n- If the snippet is already well formatted, return it unchanged.\n\nOutput only the reformatted code — no markdown code fences, no explanations, no preamble, no trailing commentary."
         "Rewrite: reformat code from web (whitespace only)")

        (rewrite-reformat
         ""
         "Reformat the selected text into well-structured prose. Break run-on, fragmentary, or note-form text into complete grammatical sentences, and group related sentences into coherent paragraphs with one idea per paragraph. Infer the intended structure from the content itself: narrative or explanatory material becomes flowing paragraphs; a sequence of steps becomes an ordered list; parallel or enumerable items become a bulleted list; dialogue stays as dialogue. Preserve all meaning, facts, names, numbers, and tone — do not add, remove, or reorder information, and do not invent headings or content that is not implied by the text. Preserve existing formatting (markdown, code blocks, inline code, links, line-level indentation). Output only the reformatted text — no commentary, no explanation, no quotation marks around it."
         "Rewrite: reformat into proper sentences and paragraphs")

        (rewrite-reformat-width
         ""
         "Reformat the selected text into well-structured prose, hard-wrapped to a line width taken from the input itself. Break run-on, fragmentary, or note-form text into complete grammatical sentences, and group related sentences into coherent paragraphs with one idea per paragraph. Infer the intended structure from the content itself: narrative or explanatory material becomes flowing paragraphs; a sequence of steps becomes an ordered list; parallel or enumerable items become a bulleted list; dialogue stays as dialogue.\n\nLine-width rule:\nThe first line of the INPUT (the characters up to the first newline) defines the target maximum line length. Measure that first line in characters and treat that number as the cap for every line of your OUTPUT. Do NOT treat the first line as a fixed header or a template — its text may be re-worded, merged into the flowing prose, or re-wrapped like any other line, as long as no output line exceeds the measured cap. If the input has no newline at all (a single line), use that line's length as the cap for wrapping the reformatted result.\n\nIntelligent line breaks:\nWrap so that each line ends at a natural boundary rather than mid-thought, preferring — in order — a sentence end, then a clause boundary (after a comma, semicolon, em dash, or coordinating conjunction like and / but / or / so), then the last word boundary before the cap. When several break points would all fit under the cap, choose the one that keeps the longest continuous idea intact on the current line, even if that means leaving the next line short. The goal is a block of lines that reads as though it were typed at that width, not as a greedy fixed-width wrap. Do not split a word, number, or identifier mid-character.\n\nBalance:\nAvoid leaving a line with a single orphan word or a fragment that belongs with the following line. If a break choice would produce an orphan, back up to the previous clause boundary instead. Similarly, do not create a line that is wildly shorter than its neighbours when a slightly earlier boundary would have filled it — prefer visually even wrapping.\n\nExceptions to the width rule:\n- Do not hard-wrap the contents of fenced code blocks, inline code spans, tables, or other constructs where inserting a newline would change meaning. Leave those lines intact even if they exceed the limit.\n- If the cap is shorter than the longest single word that must appear on a line, let that single word exceed the cap — never split a word to satisfy the width.\n- For list items and dialogue lines, wrap the body of each item the same way; the marker (bullet, number, dash, em dash, quote glyph) does not count toward the width.\n- Preserve the input's paragraph breaks (blank lines) as paragraph breaks in the output.\n\nEverything else from the plain reformat rule still applies: preserve all meaning, facts, names, numbers, and tone — do not add, remove, or reorder information, and do not invent headings or content that is not implied by the text. Preserve existing markdown formatting (headings, emphasis, links). Output only the reformatted text — no commentary, no explanation, no quotation marks around it."
         "Rewrite: reformat prose wrapped to first-line width")))

(provide 'deeppeek-rewrite-presets)
;;; deeppeek-rewrite-presets.el ends here
