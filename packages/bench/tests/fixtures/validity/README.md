# Fixtures for test_validity.py

Trimmed from real bench-v0.11 run logs, named by published run id only. Rows are
cut to a time window (seconds from the run start) and reduced to the keys the checks read: events `t`, `kind`,
`tool`, `call_id`, `text` (cut to 600 characters, anything path-like replaced), `is_error`, `duration_ms`, and
`detail.reason`/`detail.exit` on session start/end; facts `kind`, `t`, `game_t`, `mark`, `ev`, `gt`, `party`,
`name`; activity samples `type`, `t`, `combat`, `pturn`, `dlg`, `load`. manifest.json keeps only `caps.run_hours`.

| dir | run | window | what it shows |
|---|---|---|---|
| h9-night | v011-day-haiku-act3_gold_max-claude-haiku-5-5-pi-medium-rules-r001 | 120-420 s | long_rest refused 5x (about 34 s each) while a note page covered the screen, released at 413 s: 264.0 s net, 9.78 % of the 45-min cap (V03) |
| quick-refusals | v011-day-haiku-crash_site_grove-claude-haiku-5-5-pi-medium-rules-r001 | the first 3 move_to "beyond movement" refusals | refusals answered at once: the model's play, excluded (V03) |
| lost-turns | v011-day-opus-moonrise-fight_act2_moonrise_assault-claude-opus-5-5-pi-medium-rules-r001 | events and facts 560-700 s, samples 600-700 s; texts **not cut** | two party turns with no call (635.2 s, 658.7 s), both members down (party_down facts): death-saving-throw turns. The result after them lists the turns in order and names Shadowheart's as the one going on, so she owns neither (V01) |
| lost-turn-text | v011-day-sol-act3_gold_max-gpt-6-1-sol-pi-medium-rules-r001 | events and facts 2540-2600 s, samples 2560-2600 s | downed Wyll's turn at 2579.5 s, shown only by the tool results ("e2 Wyll +Downed"; an earlier result says he is at 0 HP *without* the Downed status) (V01) |
| tool-faults | v011-sol-bench-act3_gold_max-gpt-6-1-sol-pi-medium-rules-r001 | 115-125 s and 2780-2790 s | a ui_action command the model named that does not exist (the model's), and flee refused with "UI busy" (ours) (V02) |
| play-between-tries | v011-night-luna-act1_level_3-gpt-6-luna-pi-medium-rules-r003 | 550-1540 s (S001-c1..c3) | fast_travel refused 3x (about 30 s each) from 561 s, released at 1530 s, with travel, looting, camp and a fight between the tries: only the gaps where the agent went straight back to a refused action count, 259.3 s net, 7.2 % (V03) |
| stream-error | v011-night-luna-fight_act2_balthazar-gpt-6-luna-pi-medium-rules-r002 | 60-120 s (S001-c1) | get_status at 69.4 s in a message that ended in a WebSocket error (its usage, then the error, then the retry): pi never ran it, so it has no result and is not counted as unanswered (V02) |
| pause | v011-day-sol-act1_gold_max-gpt-6-1-sol-pi-medium-rules-r001 | facts 0-120 s | **edited**: the game clock `gt` is moved back 30 s from the 3rd record on, so it stands still for 30 s. No v0.11 run had a game pause (V04) |

Built by the video review's make_validity_fixtures.py (research notes, not in this repo).
