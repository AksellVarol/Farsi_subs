"""Tests for scripts/film_menu.py: the film bots' «📝 متن گفتار» button (Ali 2027-01-01) and its routing.
run: python tools/test_film_menu.py"""
import json, os, re, sys
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import film_menu as FM

fails = 0
def check(name, cond):
    global fails
    print(("ok   " if cond else "FAIL ") + name, flush=True)
    fails += 0 if cond else 1

kb = json.loads(FM.deliver_kb(123, "tr"))["inline_keyboard"]
check("Telegram menu: film, link, then speech-to-text (same label as the link bot)",
      [r[0]["text"] for r in kb] == ["🎞 فیلم با زیرنویس چسبیده", "⬇️ لینک دانلود مستقیم", "📝 متن گفتار"])
check("old buttons keep their callback data", kb[0][0]["callback_data"] == "D:file:123:tr" and kb[1][0]["callback_data"] == "D:link:123:tr")
check("Bale menu keeps the old format (no language)", json.loads(FM.deliver_kb(9))["inline_keyboard"][2][0]["callback_data"] == "D:tx:9")
check("all callback data ≤ 64 bytes", all(len(b["callback_data"].encode()) <= 64 for r in
      json.loads(FM.deliver_kb(2**40, "auto"))["inline_keyboard"] + json.loads(FM.tr_kb(2**40, "auto", "auto"))["inline_keyboard"]
      + json.loads(FM.lang_kb(2**40))["inline_keyboard"] for b in r))

sub = json.loads(FM.tr_kb(123, "tr", back_lang="tr"))["inline_keyboard"]
check("sub-choices = link bot's (📝 متن اصلی / 🌐 ترجمه فارسی / ↩️ برگشت)",
      [r[0]["text"] for r in sub] == ["📝 متن اصلی", "🌐 ترجمه فارسی", "↩️ برگشت"])

check("D:tx opens the speech-to-text menu", FM.parse("D:tx:123:tr") == {"kind": "tx_menu", "mid": "123", "lang": "tr"})
check("D:file / D:link still route to delivery", FM.parse("D:file:123:tr")["kind"] == "deliver" and FM.parse("D:link:5")["mode"] == "link")
check("X:o = original text, no translation", FM.parse(sub[0][0]["callback_data"]) == {"kind": "tx_start", "mid": "123", "lang": "tr", "translate": ""})
check("X:f = with Persian translation", FM.parse(sub[1][0]["callback_data"])["translate"] == "1")
check("back returns to the delivery menu with the language", FM.parse(sub[2][0]["callback_data"]) == {"kind": "back", "mid": "123", "lang": "tr"})
check("Bale language button", FM.parse("T:tr:77") == {"kind": "tx_lang", "mid": "77", "lang": "tr"})
check("other callbacks untouched", FM.parse("G:tr:5")["kind"] is None and FM.parse("S:5")["kind"] is None)

check("job inputs: transcript mode, Turkish kept (Bitig cache), original = no translate",
      FM.tx_inputs("tr", "") == {"deliver": "transcript", "translate": "", "lang": "tr"})
check("auto -> empty language (detect)", FM.tx_inputs("auto", "1")["lang"] == "")

# the workflow: transcript mode skips burn / publish / SRT, still backs up + queues words, restores Bitig for tr
import yaml
wf = yaml.safe_load(open(os.path.join(ROOT, ".github/workflows/subtitle.yml")))
steps = {s.get("name", ""): s for s in wf["jobs"]["hardsub"]["steps"]}
for n in ("Burn subtitles", "Publish", "Send SRT for fixing", "Save edit state (for the bot's edit commands)"):
    check(f"transcript skips '{n}'", "inputs.deliver != 'transcript'" in steps[n]["if"])
check("transcript sends the text", steps["Send transcript (speech-to-text button)"]["if"].startswith("inputs.deliver == 'transcript'"))
bk = [s for n, s in steps.items() if n.startswith("Back up the film audio")][0]
check("backup + film-vocab still run for transcripts", "transcript" not in bk["if"] and "film_backup.py backup" in bk["run"]
      and "film-vocab.yml" in bk["run"])
asr = [s for s in wf["jobs"]["hardsub"]["steps"] if s.get("uses") == "./.github/actions/asr-setup"][0]
check("Bitig cache restored for lang=tr, skipped for «متن اصلی» (TinyASR only)", "inputs.lang == 'tr'" in asr["with"]["bitig"]
      and "inputs.deliver != 'transcript' || inputs.translate == '1'" in asr["with"]["bitig"])
lk = yaml.safe_load(open(os.path.join(ROOT, ".github/workflows/link.yml")))
lka = [s for j in lk["jobs"].values() for s in j["steps"] if s.get("uses") == "./.github/actions/asr-setup"][0]
check("link bot: Bitig cache only for the Persian-translation transcript", "inputs.translate == '1'" in lka["with"]["bitig"])
run = steps["Transcribe and translate"]["run"]
check("original text = --transcribe-only (no translation)", re.search(r'translate \}\}" = "1".*?else\s+python scripts/make_subs.py in/src "\$\{\{ inputs.model \}\}" --transcribe-only', run, re.S))
check("names follow out_name.py (<name>.orig.txt / .fa.txt)", 'dl/$S.orig.txt' in run and 'dl/$S.fa.txt' in run)

print("FAILED" if fails else "all ok", fails)
sys.exit(1 if fails else 0)
