"""
S5 (Eren Görkem Çolak, 4 Dec): working tools for the Master's page when the requirement is a game or a tool.

A requirement such as "XOX oyunu" or "hesap makinesi" is not a list of records: the page itself must play or
calculate. The Frontend agent writes that page; when its page does not work (no page, a JavaScript error, no
buttons), the Master's page takes over, and for the common tools it carries a working one from here:
tic-tac-toe, calculator, number guessing, rock-paper-scissors, unit converter, stopwatch / countdown, body mass
index, dice / coin, password generator, hangman and a memory game.

Each tool is one JavaScript function TOOL(root, save) that builds itself inside `root` and calls
save(outcome) when a game ends or a calculation is done. `outcome` carries the usual names
(winner, player_name, score, result, input, summary...); the page maps them onto the contract's own request
fields, so the result lands in whatever table the planner made (games, scores, results...).
"""

from __future__ import annotations

import re
from typing import Optional

from src.master.contract_completion import fold


def _w(*patterns: str) -> "re.Pattern[str]":
    return re.compile(r"\b(?:" + "|".join(patterns) + r")\b")


# Order matters: the first match wins ("vücut kitle indeksi hesaplayıcı" is BMI, not a calculator)
TOOL_PATTERNS = (
    ("xox", _w(r"xox", r"tic.?tac.?toe", r"tris", r"x ?o ?x", r"uc tas", r"x ve o")),
    ("rps", _w(r"tas.?kagit.?makas\w*", r"rock.?paper.?scissors?", r"tas kagit")),
    ("hangman", _w(r"adam asmaca\w*", r"hangman", r"kelime tahmin\w*", r"kelime bul\w*")),
    ("memory", _w(r"hafiza\w*", r"memory", r"eslestir\w*", r"kart eslestirme\w*")),
    ("snake", _w(r"yilan\w*", r"snake")),
    ("quiz", _w(r"bilgi yarismasi\w*", r"quiz\w*", r"soru cevap\w*", r"test coz\w*", r"trivia", r"yarisma\w*")),
    ("guess", _w(r"sayi tahmin\w*", r"tahmin oyun\w*", r"guess\w*", r"sayi bul\w*", r"tahmin\w*")),
    ("dice", _w(r"zar\w*", r"dice", r"yazi tura\w*", r"coin\w*", r"para at\w*")),
    ("bmi", _w(r"vki", r"vucut kitle\w*", r"bmi", r"beden kitle\w*", r"ideal kilo\w*")),
    ("password", _w(r"sifre olustur\w*", r"sifre uret\w*", r"parola olustur\w*", r"parola uret\w*",
                    r"password gen\w*", r"guclu sifre\w*")),
    ("timer", _w(r"kronometre\w*", r"stopwatch", r"zamanlayici\w*", r"timer\w*", r"pomodoro\w*",
                 r"geri sayim\w*", r"sayac\w*", r"countdown")),
    ("converter", _w(r"donustur\w*", r"cevir\w*", r"converter", r"birim\w*", r"unit\w*")),
    ("calculator", _w(r"hesap makinesi\w*", r"calculator", r"dort islem\w*", r"hesaplayici\w*",
                      r"hesaplama\w*", r"islem yap\w*")),
)

TOOL_NAMES = {
    "xox": "XOX", "rps": "Taş Kağıt Makas", "hangman": "Adam Asmaca", "memory": "Hafıza Oyunu",
    "guess": "Sayı Tahmin", "dice": "Zar", "bmi": "Vücut Kitle İndeksi", "password": "Şifre Oluşturucu",
    "timer": "Kronometre", "converter": "Birim Dönüştürücü", "calculator": "Hesap Makinesi", "snake": "Yılan Oyunu",
    "quiz": "Bilgi Yarışması",
}


def choose_tool(text: str) -> Optional[str]:
    """The tool the requirement asks for (a key of TOOL_JS), or None when it is none of the known ones."""
    folded = fold(text)
    for name, pattern in TOOL_PATTERNS:
        if pattern.search(folded):
            return name
    return None


def tool_title(name: Optional[str], text: str = "") -> str:
    if name == "timer" and re.search(r"geri sayim|zamanlayici|timer|pomodoro|countdown", fold(text)):
        return "Pomodoro" if "pomodoro" in fold(text) else "Zamanlayıcı"
    if name == "dice" and re.search(r"yazi tura|coin|para at", fold(text)):
        return "Yazı Tura"
    return TOOL_NAMES.get(name or "", "")


def tool_js(name: Optional[str], text: str = "") -> str:
    """JavaScript defining TOOL(root, save) and TOOL_MODE for the page; empty when there is no such tool."""
    body = TOOL_JS.get(name or "")
    if not body:
        return ""
    folded = fold(text)
    mode = ""
    if name == "timer" and re.search(r"geri sayim|zamanlayici|timer|pomodoro|countdown", folded):
        mode = "pomodoro" if "pomodoro" in folded else "countdown"
    if name == "dice" and re.search(r"yazi tura|coin|para at", folded):
        mode = "coin"
    return f'const TOOL_MODE = "{mode}";\n{body.strip()}\n'


_XOX = r"""
function TOOL(root, save) {
  const p1 = el("input", { placeholder: "X" }), p2 = el("input", { placeholder: "O" });
  root.append(el("form", { onsubmit: (e) => e.preventDefault() },
    [el("label", {}, ["X oyuncusu", p1]), el("label", {}, ["O oyuncusu", p2])]));
  const status = el("div", { className: "display" });
  const board = el("div", { className: "board" });
  const again = el("button", { type: "button", className: "secondary", textContent: "Yeni oyun" });
  root.append(status, board, again);
  const LINES = [[0,1,2],[3,4,5],[6,7,8],[0,3,6],[1,4,7],[2,5,8],[0,4,8],[2,4,6]];
  let cells, turn, over, moves;
  const nameOf = (mark) => (mark === "X" ? p1.value : p2.value).trim() || mark;
  function draw() {
    board.replaceChildren(...cells.map((v, i) => el("button", {
      type: "button", className: "cell", textContent: v, disabled: over || !!v, onclick: () => play(i) })));
    if (!over) status.textContent = "Sıra: " + turn + " (" + nameOf(turn) + ")";
  }
  function start() { cells = Array(9).fill(""); turn = "X"; over = false; moves = 0; draw(); }
  function play(i) {
    if (over || cells[i]) return;
    cells[i] = turn;
    moves++;
    const won = LINES.some((l) => l.every((k) => cells[k] === turn));
    if (won || moves === 9) {
      over = true;
      const winner = won ? nameOf(turn) : "Berabere";
      status.textContent = won ? winner + " (" + turn + ") kazandı!" : "Berabere!";
      save({ player1: nameOf("X"), player2: nameOf("O"), winner, player_name: winner, result: status.textContent,
             summary: status.textContent, score: won ? 1 : 0, moves });
    } else {
      turn = turn === "X" ? "O" : "X";
    }
    draw();
  }
  again.onclick = start;
  start();
}
"""

_CALCULATOR = r"""
function TOOL(root, save) {
  const line = el("div", { className: "meta" });
  const display = el("div", { className: "display", textContent: "0" });
  const keys = el("div", { className: "keys" });
  root.append(line, display, keys);
  // cur keeps a JavaScript number text ("2.5"); the screen and the saved text use the Turkish comma ("2,5")
  let cur = "0", acc = null, op = null, fresh = false, chain = [];
  const fmt = (n) => Number.isFinite(n) ? String(Math.round(n * 1e10) / 1e10) : "Hata";
  const tr = (s) => String(s).replace(".", ",");
  const calc = (a, o, b) => o === "+" ? a + b : o === "−" ? a - b : o === "×" ? a * b : (b === 0 ? NaN : a / b);
  function clear() { cur = "0"; acc = null; op = null; fresh = false; chain = []; line.textContent = ""; }
  function press(k) {
    if (cur === "Hata" && k !== "C") clear();
    if (/^[0-9]$/.test(k)) {
      if (op === null && fresh) chain = [];  // a new number after "=" starts a new calculation
      cur = fresh || cur === "0" ? k : (cur.replace("-", "").replace(".", "").length >= 15 ? cur : cur + k);
      fresh = false;
    }
    else if (k === ",") { if (fresh) { cur = "0"; fresh = false; } if (!cur.includes(".")) cur += "."; }
    else if (k === "C") clear();
    else if (k === "⌫") { if (!fresh) cur = cur.length > 1 && cur !== "-0" ? cur.slice(0, -1).replace(/^-$/, "0") : "0"; }
    else if (k === "=") {
      if (op === null) return;
      const b = Number(cur), r = calc(acc, op, b);
      const text = chain.concat(tr(fmt(b))).join(" ");
      cur = fmt(r); line.textContent = text + " ="; acc = null; op = null; fresh = true; chain = [];
      if (cur !== "Hata") save({ input: text, expression: text, operation: text, result: tr(cur), output: tr(cur),
                                  value: r, score: r, summary: text + " = " + tr(cur) });
    } else {
      if (op !== null && fresh) { op = k; chain[chain.length - 1] = k; line.textContent = chain.join(" "); }
      else {
        chain.push(tr(fmt(Number(cur))), k);
        acc = op === null ? Number(cur) : calc(acc, op, Number(cur));
        cur = fmt(acc); op = k; fresh = true; line.textContent = chain.join(" ");
        if (cur === "Hata") { line.textContent = ""; chain = []; acc = null; op = null; }
      }
    }
    display.textContent = tr(cur);
  }
  for (const k of ["C", "⌫", "÷", "×", "7", "8", "9", "−", "4", "5", "6", "+", "1", "2", "3", "=", "0", ","]) {
    keys.append(el("button", { type: "button", className: /[0-9,]/.test(k) ? "secondary" : "", textContent: k,
                               onclick: () => press(k) }));
  }
  const MAP = { "/": "÷", "*": "×", "-": "−", "+": "+", "Enter": "=", "=": "=", "Escape": "C", "Backspace": "⌫",
                ",": ",", ".": "," };
  document.addEventListener("keydown", (e) => {
    if (e.target && /input|textarea|select/i.test(e.target.tagName)) return;
    const k = /^[0-9]$/.test(e.key) ? e.key : MAP[e.key];
    if (k) { e.preventDefault(); press(k); }
  });
}
"""

_GUESS = r"""
function TOOL(root, save) {
  const name = el("input", { placeholder: "Adın" });
  const guess = el("input", { type: "number", min: 1, max: 100, required: true });
  const status = el("div", { className: "display" });
  const form = el("form", {}, [el("label", {}, ["Oyuncu", name]), el("label", {}, ["Tahminin (1-100)", guess]),
                                el("button", { type: "submit", textContent: "Tahmin et" })]);
  const again = el("button", { type: "button", className: "secondary", textContent: "Yeni oyun" });
  root.append(status, form, again);
  let secret, tries, over;
  function start() {
    secret = 1 + Math.floor(Math.random() * 100); tries = 0; over = false; guess.value = "";
    status.textContent = "1 ile 100 arasında bir sayı tuttum. Tahmin et!";
  }
  form.onsubmit = (e) => {
    e.preventDefault();
    if (over) return;
    const g = Number(guess.value);
    if (!Number.isInteger(g) || g < 1 || g > 100) { status.textContent = "1 ile 100 arasında bir tam sayı yaz."; return; }
    tries++;
    if (g === secret) {
      over = true;
      const who = name.value.trim() || "Oyuncu";
      status.textContent = "Bildin! Sayı " + secret + ", " + tries + " denemede.";
      save({ player_name: who, winner: who, score: tries, attempts: tries, tries, value: secret,
             result: tries + " denemede bildi", summary: who + ": " + tries + " denemede bildi" });
    } else {
      status.textContent = (g < secret ? "Daha büyük" : "Daha küçük") + " bir sayı dene. (" + tries + ". deneme)";
    }
    guess.value = "";
    guess.focus();
  };
  again.onclick = start;
  start();
}
"""

_RPS = r"""
function TOOL(root, save) {
  const name = el("input", { placeholder: "Adın" });
  root.append(el("form", { onsubmit: (e) => e.preventDefault() }, [el("label", {}, ["Oyuncu", name])]));
  const status = el("div", { className: "display", textContent: "Seçimini yap." });
  const score = el("p", { className: "meta" });
  const row = el("div", { className: "row-actions" });
  const MOVES = ["Taş", "Kağıt", "Makas"], BEATS = { "Taş": "Makas", "Kağıt": "Taş", "Makas": "Kağıt" };
  let wins = 0, losses = 0, draws = 0;
  const show = () => { score.textContent = "Sen " + wins + " - " + losses + " Bilgisayar (berabere: " + draws + ")"; };
  for (const m of MOVES) {
    row.append(el("button", { type: "button", textContent: m, onclick: () => {
      const pc = MOVES[Math.floor(Math.random() * 3)];
      const who = name.value.trim() || "Oyuncu";
      let result;
      if (pc === m) { result = "Berabere"; draws++; }
      else if (BEATS[m] === pc) { result = "Kazandın"; wins++; }
      else { result = "Kaybettin"; losses++; }
      status.textContent = "Sen: " + m + " · Bilgisayar: " + pc + " → " + result;
      show();
      save({ player_name: who, player1: who, player2: "Bilgisayar", winner: result === "Kazandın" ? who :
             result === "Kaybettin" ? "Bilgisayar" : "Berabere", score: wins, result, input: m, output: pc,
             summary: status.textContent });
    } }));
  }
  const reset = el("button", { type: "button", className: "secondary", textContent: "Skoru sıfırla",
                               onclick: () => { wins = losses = draws = 0; show(); status.textContent = "Seçimini yap."; } });
  root.append(status, row, score, reset);
  show();
}
"""

_CONVERTER = r"""
function TOOL(root, save) {
  const UNITS = {
    "Uzunluk": { "milimetre": 0.001, "santimetre": 0.01, "metre": 1, "kilometre": 1000, "inç": 0.0254,
                 "ayak (feet)": 0.3048, "mil": 1609.344 },
    "Ağırlık": { "miligram": 0.001, "gram": 1, "kilogram": 1000, "ton": 1e6, "ons": 28.349523125,
                 "pound": 453.59237 },
    "Hacim": { "mililitre": 0.001, "litre": 1, "metreküp": 1000, "galon (ABD)": 3.785411784 },
    "Süre": { "saniye": 1, "dakika": 60, "saat": 3600, "gün": 86400, "hafta": 604800 },
    "Sıcaklık": { "Celsius": 0, "Fahrenheit": 0, "Kelvin": 0 },
  };
  const kind = el("select"), from = el("select"), to = el("select");
  const value = el("input", { type: "number", step: "any", value: "1", required: true });
  const result = el("div", { className: "display" });
  for (const k of Object.keys(UNITS)) kind.append(el("option", { value: k, textContent: k }));
  function fillUnits() {
    const names = Object.keys(UNITS[kind.value]);
    from.replaceChildren(...names.map((n) => el("option", { value: n, textContent: n })));
    to.replaceChildren(...names.map((n) => el("option", { value: n, textContent: n })));
    to.selectedIndex = Math.min(1, names.length - 1);
    result.textContent = "";
  }
  const toC = (v, u) => u === "Fahrenheit" ? (v - 32) * 5 / 9 : u === "Kelvin" ? v - 273.15 : v;
  const fromC = (c, u) => u === "Fahrenheit" ? c * 9 / 5 + 32 : u === "Kelvin" ? c + 273.15 : c;
  const fmt = (n) => String(Math.round(n * 1e6) / 1e6).replace(".", ",");
  const form = el("form", {}, [el("label", {}, ["Tür", kind]), el("label", {}, ["Değer", value]),
                                el("label", {}, ["Birimden", from]), el("label", {}, ["Birime", to]),
                                el("button", { type: "submit", textContent: "Çevir" })]);
  form.onsubmit = (e) => {
    e.preventDefault();
    const v = Number(value.value);
    if (!Number.isFinite(v)) { result.textContent = "Geçerli bir sayı yaz."; return; }
    const out = kind.value === "Sıcaklık" ? fromC(toC(v, from.value), to.value)
                                          : v * UNITS[kind.value][from.value] / UNITS[kind.value][to.value];
    const input = fmt(v) + " " + from.value, res = fmt(out) + " " + to.value;
    result.textContent = input + " = " + res;
    save({ input, result: res, output: res, from_unit: from.value, to_unit: to.value, value: out, score: out,
           summary: result.textContent });
  };
  kind.onchange = fillUnits;
  root.append(form, result);
  fillUnits();
}
"""

_TIMER = r"""
function TOOL(root, save) {
  const countdown = TOOL_MODE === "countdown" || TOOL_MODE === "pomodoro";
  const display = el("div", { className: "display", textContent: "00:00.0" });
  const minutes = el("input", { type: "number", min: 1, max: 600, value: TOOL_MODE === "pomodoro" ? "25" : "5" });
  const laps = el("ul", { className: "rows" });
  const startBtn = el("button", { type: "button", textContent: "Başlat" });
  const stopBtn = el("button", { type: "button", className: "secondary", textContent: "Durdur" });
  const resetBtn = el("button", { type: "button", className: "secondary", textContent: "Sıfırla" });
  const lapBtn = el("button", { type: "button", className: "secondary", textContent: "Tur" });
  let startedAt = 0, elapsed = 0, timer = null;
  const fmt = (ms) => { const s = Math.max(0, ms) / 1000; const m = Math.floor(s / 60);
    return String(m).padStart(2, "0") + ":" + (s % 60).toFixed(1).padStart(4, "0"); };
  const total = () => elapsed + (timer ? Date.now() - startedAt : 0);
  const goal = () => Math.max(1, Number(minutes.value) || 1) * 60000;
  function tick() {
    if (countdown) {
      const left = goal() - total();
      display.textContent = fmt(left);
      if (left <= 0) { stop(true); display.textContent = "Süre doldu!"; }
    } else display.textContent = fmt(total());
  }
  function start() { if (timer) return; startedAt = Date.now(); timer = setInterval(tick, 100); }
  function stop(finished) {
    if (!timer) return;
    elapsed = total(); clearInterval(timer); timer = null;
    const secs = Math.round(elapsed / 100) / 10;
    const text = countdown ? (finished ? fmt(goal()) + " geri sayım tamamlandı" : fmt(elapsed) + " sonra durduruldu")
                           : fmt(elapsed);
    if (secs > 0) save({ duration: secs, seconds: secs, time_seconds: secs, value: secs, score: secs, result: text,
                         summary: text });
  }
  startBtn.onclick = start;
  stopBtn.onclick = () => { stop(false); tick(); };
  resetBtn.onclick = () => { clearInterval(timer); timer = null; elapsed = 0; laps.replaceChildren(); tick(); };
  lapBtn.onclick = () => { if (timer) laps.prepend(el("li", { textContent: (laps.children.length + 1) + ". tur: " + fmt(total()) })); };
  if (countdown) root.append(el("form", { onsubmit: (e) => e.preventDefault() }, [el("label", {}, ["Dakika", minutes])]));
  root.append(display, el("div", { className: "row-actions" }, countdown ? [startBtn, stopBtn, resetBtn]
                                                                          : [startBtn, stopBtn, lapBtn, resetBtn]));
  if (!countdown) root.append(laps);
  minutes.oninput = tick;
  tick();
}
"""

_BMI = r"""
function TOOL(root, save) {
  const weight = el("input", { type: "number", step: "any", min: 1, required: true });
  const height = el("input", { type: "number", step: "any", min: 30, required: true });
  const result = el("div", { className: "display" });
  const form = el("form", {}, [el("label", {}, ["Kilo (kg)", weight]), el("label", {}, ["Boy (cm)", height]),
                                el("button", { type: "submit", textContent: "Hesapla" })]);
  form.onsubmit = (e) => {
    e.preventDefault();
    const w = Number(weight.value), h = Number(height.value) / 100;
    if (!(w > 0) || !(h > 0)) { result.textContent = "Kilo ve boyu yaz."; return; }
    const bmi = Math.round(w / (h * h) * 10) / 10;
    const label = bmi < 18.5 ? "Zayıf" : bmi < 25 ? "Normal" : bmi < 30 ? "Fazla kilolu" : "Obez";
    result.textContent = "VKİ: " + String(bmi).replace(".", ",") + " (" + label + ")";
    save({ weight: w, height: Number(height.value), value: bmi, score: bmi, bmi, result: result.textContent,
           category: label, input: w + " kg, " + height.value + " cm", summary: result.textContent });
  };
  root.append(form, result);
}
"""

_DICE = r"""
function TOOL(root, save) {
  const coin = TOOL_MODE === "coin";
  const count = el("input", { type: "number", min: 1, max: 6, value: "2" });
  const result = el("div", { className: "display", textContent: coin ? "Para atmaya hazır." : "Zar atmaya hazır." });
  const roll = el("button", { type: "button", textContent: coin ? "Para at" : "Zar at" });
  if (!coin) root.append(el("form", { onsubmit: (e) => e.preventDefault() }, [el("label", {}, ["Zar sayısı", count])]));
  roll.onclick = () => {
    if (coin) {
      const side = Math.random() < 0.5 ? "Yazı" : "Tura";
      result.textContent = side;
      save({ result: side, output: side, value: side === "Yazı" ? 1 : 0, score: side === "Yazı" ? 1 : 0, summary: side });
      return;
    }
    const n = Math.min(6, Math.max(1, Number(count.value) || 1));
    const faces = Array.from({ length: n }, () => 1 + Math.floor(Math.random() * 6));
    const sum = faces.reduce((a, b) => a + b, 0);
    result.textContent = faces.join("  ") + (n > 1 ? "  (toplam " + sum + ")" : "");
    save({ input: n + " zar", result: faces.join(", "), output: faces.join(", "), value: sum, score: sum,
           summary: result.textContent });
  };
  root.append(result, roll);
}
"""

_PASSWORD = r"""
function TOOL(root, save) {
  const length = el("input", { type: "number", min: 6, max: 64, value: "16" });
  const upper = el("input", { type: "checkbox", checked: true });
  const digits = el("input", { type: "checkbox", checked: true });
  const symbols = el("input", { type: "checkbox", checked: true });
  const result = el("div", { className: "display" });
  const copy = el("button", { type: "button", className: "secondary", textContent: "Kopyala" });
  const form = el("form", {}, [el("label", {}, ["Uzunluk", length]), el("label", {}, ["Büyük harf", upper]),
                                el("label", {}, ["Rakam", digits]), el("label", {}, ["Sembol", symbols]),
                                el("button", { type: "submit", textContent: "Oluştur" })]);
  form.onsubmit = (e) => {
    e.preventDefault();
    let chars = "abcdefghijkmnopqrstuvwxyz";
    if (upper.checked) chars += "ABCDEFGHJKLMNPQRSTUVWXYZ";
    if (digits.checked) chars += "23456789";
    if (symbols.checked) chars += "!@#$%&*?-_+=";
    const n = Math.min(64, Math.max(6, Number(length.value) || 16));
    const bytes = new Uint32Array(n);
    crypto.getRandomValues(bytes);
    result.textContent = Array.from(bytes, (b) => chars[b % chars.length]).join("");
    const kinds = ["küçük harf"].concat(upper.checked ? ["büyük harf"] : [], digits.checked ? ["rakam"] : [],
                                        symbols.checked ? ["sembol"] : []);
    // the password itself never goes to the server, only how it was made
    save({ input: n + " karakter: " + kinds.join(", "), result: n + " karakterlik şifre oluşturuldu", value: n,
           score: n, summary: n + " karakter (" + kinds.join(", ") + ")" });
  };
  copy.onclick = async () => {
    try { await navigator.clipboard.writeText(result.textContent); say("Şifre kopyalandı.", true); }
    catch (err) { say("Kopyalanamadı: şifreyi seçip kopyalayın."); }
  };
  root.append(form, result, copy);
}
"""

_HANGMAN = r"""
function TOOL(root, save) {
  const WORDS = ["bilgisayar", "kitaplık", "kalem", "deniz", "güneş", "ağaç", "araba", "okul", "telefon",
                 "pencere", "müzik", "bahçe", "çiçek", "kelebek", "yıldız", "şehir", "öğretmen", "kütüphane",
                 "bulut", "dağ", "ırmak", "sandalye", "yazılım", "ekran", "klavye", "fırın", "gözlük"];
  const LETTERS = "abcçdefgğhıijklmnoöprsştuüvyz".split("");
  const name = el("input", { placeholder: "Adın" });
  root.append(el("form", { onsubmit: (e) => e.preventDefault() }, [el("label", {}, ["Oyuncu", name])]));
  const word = el("div", { className: "display" });
  const status = el("p", { className: "meta" });
  const keys = el("div", { className: "row-actions" });
  const again = el("button", { type: "button", className: "secondary", textContent: "Yeni kelime" });
  root.append(word, status, keys, again);
  const MAX = 6;
  let secret, found, wrong, over;
  const up = (s) => s.toLocaleUpperCase("tr");
  function draw() {
    word.textContent = secret.split("").map((c) => found.has(c) ? up(c) : "_").join(" ");
    keys.replaceChildren(...LETTERS.map((c) => el("button", { type: "button", textContent: up(c),
      className: found.has(c) || wrong.has(c) ? "secondary" : "", disabled: over || found.has(c) || wrong.has(c),
      onclick: () => guess(c) })));
    if (!over) status.textContent = "Kalan hak: " + (MAX - wrong.size) + (wrong.size ? " · Yanlış: " + [...wrong].map(up).join(", ") : "");
  }
  function start() { secret = WORDS[Math.floor(Math.random() * WORDS.length)]; found = new Set(); wrong = new Set(); over = false; draw(); }
  function guess(c) {
    if (over) return;
    (secret.includes(c) ? found : wrong).add(c);
    const won = secret.split("").every((x) => found.has(x));
    if (won || wrong.size >= MAX) {
      over = true;
      const who = name.value.trim() || "Oyuncu";
      status.textContent = (won ? "Kazandın! " : "Kaybettin. ") + "Kelime: " + up(secret);
      save({ player_name: who, winner: won ? who : "Bilgisayar", result: won ? "Kazandı" : "Kaybetti",
             score: won ? MAX - wrong.size : 0, attempts: found.size + wrong.size, input: secret,
             summary: who + ": " + status.textContent });
    }
    draw();
  }
  again.onclick = start;
  start();
}
"""

_MEMORY = r"""
function TOOL(root, save) {
  const SYMBOLS = ["🍎", "🍌", "🍇", "🍒", "🍉", "🍋", "🥝", "🍑"];
  const name = el("input", { placeholder: "Adın" });
  root.append(el("form", { onsubmit: (e) => e.preventDefault() }, [el("label", {}, ["Oyuncu", name])]));
  const status = el("div", { className: "display" });
  const board = el("div", { className: "board four" });
  const again = el("button", { type: "button", className: "secondary", textContent: "Yeni oyun" });
  root.append(status, board, again);
  let cards, open, done, moves, busy;
  function draw() {
    board.replaceChildren(...cards.map((s, i) => el("button", { type: "button", className: "cell",
      textContent: open.includes(i) || done.has(i) ? s : "", disabled: done.has(i), onclick: () => flip(i) })));
    status.textContent = done.size === cards.length ? "Bitti! " + moves + " hamle." : "Hamle: " + moves;
  }
  function start() {
    cards = SYMBOLS.concat(SYMBOLS).map((s) => [Math.random(), s]).sort((a, b) => a[0] - b[0]).map((x) => x[1]);
    open = []; done = new Set(); moves = 0; busy = false; draw();
  }
  function flip(i) {
    if (busy || open.includes(i) || done.has(i)) return;
    open.push(i);
    if (open.length === 2) {
      moves++;
      const [a, b] = open;
      if (cards[a] === cards[b]) { done.add(a); done.add(b); open = []; }
      else { busy = true; setTimeout(() => { open = []; busy = false; draw(); }, 700); }
    }
    draw();
    if (done.size === cards.length) {
      const who = name.value.trim() || "Oyuncu";
      save({ player_name: who, winner: who, score: moves, attempts: moves, moves, result: moves + " hamlede bitirdi",
             summary: who + ": " + moves + " hamle" });
    }
  }
  again.onclick = start;
  start();
}
"""

_SNAKE = r"""
function TOOL(root, save) {
  const N = 18, SIZE = 18;
  const name = el("input", { placeholder: "Adın" });
  root.append(el("form", { onsubmit: (e) => e.preventDefault() }, [el("label", {}, ["Oyuncu", name])]));
  const status = el("div", { className: "display", textContent: "Skor: 0" });
  const hint = el("p", { className: "meta", textContent: "Başlat'a bas; yön için ok tuşları, WASD ya da aşağıdaki oklar." });
  const canvas = el("canvas", { width: N * SIZE, height: N * SIZE, className: "game-canvas" });
  const ctx = canvas.getContext("2d");
  const startBtn = el("button", { type: "button", textContent: "Başlat" });
  const pad = el("div", { className: "keys pad" });
  const DIRS = { "↑": [0, -1], "←": [-1, 0], "↓": [0, 1], "→": [1, 0] };
  root.append(hint, status, canvas, el("div", { className: "row-actions" }, [startBtn]), pad);
  let snake, dir, next, food, score, timer = null;
  function place() {
    do { food = [Math.floor(Math.random() * N), Math.floor(Math.random() * N)]; }
    while (snake.some(([x, y]) => x === food[0] && y === food[1]));
  }
  function draw() {
    ctx.fillStyle = "#f3f4f6"; ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.fillStyle = "#dc2626"; ctx.fillRect(food[0] * SIZE + 2, food[1] * SIZE + 2, SIZE - 4, SIZE - 4);
    snake.forEach(([x, y], i) => { ctx.fillStyle = i === 0 ? "#1d4ed8" : "#2563eb"; ctx.fillRect(x * SIZE + 1, y * SIZE + 1, SIZE - 2, SIZE - 2); });
  }
  function turn(d) {
    const [dx, dy] = DIRS[d];
    if (dx !== -dir[0] || dy !== -dir[1]) next = [dx, dy];  // no turning back into itself
  }
  function step() {
    dir = next;
    const head = [snake[0][0] + dir[0], snake[0][1] + dir[1]];
    const hit = head[0] < 0 || head[1] < 0 || head[0] >= N || head[1] >= N ||
                snake.some(([x, y]) => x === head[0] && y === head[1]);
    if (hit) {
      clearInterval(timer); timer = null;
      const who = name.value.trim() || "Oyuncu";
      status.textContent = "Oyun bitti! Skor: " + score;
      startBtn.textContent = "Yeniden başlat";
      save({ player_name: who, winner: who, score, points: score, result: "Skor " + score, summary: who + ": " + score + " puan" });
      return;
    }
    snake.unshift(head);
    if (head[0] === food[0] && head[1] === food[1]) { score++; place(); } else snake.pop();
    status.textContent = "Skor: " + score;
    draw();
  }
  function start() {
    clearInterval(timer);
    snake = [[8, 9], [7, 9], [6, 9]]; dir = [1, 0]; next = [1, 0]; score = 0; place(); draw();
    status.textContent = "Skor: 0";
    timer = setInterval(step, 140);
  }
  for (const d of ["", "↑", "", "←", "↓", "→"]) {
    pad.append(d ? el("button", { type: "button", className: "secondary", textContent: d, onclick: () => turn(d) })
                 : el("span"));
  }
  const KEYS = { ArrowUp: "↑", ArrowLeft: "←", ArrowDown: "↓", ArrowRight: "→", w: "↑", a: "←", s: "↓", d: "→" };
  document.addEventListener("keydown", (e) => {
    if (!timer || (e.target && /input|textarea|select/i.test(e.target.tagName))) return;
    if (KEYS[e.key]) { e.preventDefault(); turn(KEYS[e.key]); }
  });
  startBtn.onclick = start;
  snake = [[8, 9], [7, 9], [6, 9]]; dir = [1, 0]; next = [1, 0]; score = 0; place(); draw();
}
"""

_QUIZ = r"""
function TOOL(root, save) {
  const QUESTIONS = [
    ["Türkiye'nin başkenti neresidir?", ["İstanbul", "Ankara", "İzmir", "Bursa"], 1],
    ["7 × 8 kaçtır?", ["54", "56", "63", "48"], 1],
    ["Güneş sistemindeki en büyük gezegen hangisidir?", ["Mars", "Satürn", "Jüpiter", "Dünya"], 2],
    ["Su deniz seviyesinde kaç derecede kaynar?", ["90 °C", "100 °C", "110 °C", "80 °C"], 1],
    ["Bir yılda kaç ay vardır?", ["10", "11", "12", "13"], 2],
    ["İstanbul hangi yıl fethedildi?", ["1071", "1299", "1453", "1923"], 2],
    ["Dünya'nın doğal uydusu hangisidir?", ["Ay", "Phobos", "Titan", "Europa"], 0],
    ["Bir üçgenin iç açıları toplamı kaç derecedir?", ["90", "180", "270", "360"], 1],
    ["Türkiye Cumhuriyeti hangi yıl kuruldu?", ["1920", "1923", "1938", "1919"], 1],
    ["Bir saatte kaç dakika vardır?", ["30", "60", "90", "100"], 1],
  ];
  const name = el("input", { placeholder: "Adın" });
  root.append(el("form", { onsubmit: (e) => e.preventDefault() }, [el("label", {}, ["Yarışmacı", name])]));
  const status = el("p", { className: "meta" });
  const question = el("div", { className: "display" });
  const answers = el("div", { className: "row-actions" });
  const again = el("button", { type: "button", className: "secondary", textContent: "Yeniden başla" });
  root.append(status, question, answers, again);
  let order, index, correct, locked;
  function show() {
    if (index >= order.length) {
      const who = name.value.trim() || "Yarışmacı";
      question.textContent = "Bitti! " + order.length + " sorudan " + correct + " doğru.";
      answers.replaceChildren();
      status.textContent = "";
      save({ player_name: who, winner: who, score: correct, correct, wrong: order.length - correct,
             total_questions: order.length, result: correct + "/" + order.length, summary: who + ": " + correct + "/" + order.length });
      return;
    }
    const [text, options, right] = QUESTIONS[order[index]];
    status.textContent = "Soru " + (index + 1) + "/" + order.length + " · Doğru: " + correct;
    question.textContent = text;
    locked = false;
    answers.replaceChildren(...options.map((o, i) => el("button", { type: "button", textContent: o, onclick: () => {
      if (locked) return;
      locked = true;
      if (i === right) correct++;
      status.textContent = (i === right ? "Doğru! " : "Yanlış. Doğrusu: " + options[right] + ". ") + "Doğru: " + correct;
      setTimeout(() => { index++; show(); }, 700);
    } })));
  }
  function start() {
    order = QUESTIONS.map((_, i) => [Math.random(), i]).sort((a, b) => a[0] - b[0]).map((x) => x[1]);
    index = 0; correct = 0; show();
  }
  again.onclick = start;
  start();
}
"""

TOOL_JS = {
    "xox": _XOX, "calculator": _CALCULATOR, "guess": _GUESS, "rps": _RPS, "converter": _CONVERTER,
    "timer": _TIMER, "bmi": _BMI, "dice": _DICE, "password": _PASSWORD, "hangman": _HANGMAN, "memory": _MEMORY,
    "snake": _SNAKE, "quiz": _QUIZ,
}
