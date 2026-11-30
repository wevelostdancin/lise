# M2 re-measurement: fixed prompt, run 1

Model: deepseek/deepseek-v4.1-flash-1017. Corpus: offline rebuild of real2.db (bench/golden/real/rebuild_db.py; 35/35 quotes verified). Match quotes: contains; include_extra: false. Prompt version: 8b69546a1417.

The prompt now names the closed analysis_scope vocabulary and the free timepoint. No paper was lost; the model emitted analysis_scope on 32 claims and timepoint on 30. This is one sample of the fixed prompt.

Arena (35 golden claims): matched 21, missed 14, extra 95, micro-F1 0.3095, study_type F1 0.7143, direction F1 0.64. Refused papers: none.
