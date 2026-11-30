# M2 re-measurement: old prompt

Model: deepseek/deepseek-v4.1-flash-1017. Corpus: offline rebuild of real2.db (bench/golden/real/rebuild_db.py; 35/35 quotes verified). Match quotes: contains; include_extra: false. Prompt version: 62b78b6adfc4.

This is the before-the-fix measurement. The prompt listed analysis_scope as an allowed key but not its closed vocabulary, so the model wrote 'single case' / 'literature review' and the seam rejected every claim of pmc13724396 (10 rejected: the paper was lost).

Receipts and per-case numbers: bench/results-m2-deepseek-2026-11-30.json.

Arena (35 golden claims): matched 27, missed 8, extra 81, micro-F1 0.2873, study_type F1 0.8387, direction F1 0.75. Refused papers: pmc13724396.
