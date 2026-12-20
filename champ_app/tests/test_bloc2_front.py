"""Écran d'aperçu : plus de faux champ silencieux (erreurs claires), outil de simulation masqué.

Vérifié aussi dans un vrai Chromium ; ces tests tournent en CI avec Node.js (ignorés sans Node)."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="Node.js non installé")

APERCU = (Path(__file__).resolve().parent.parent / "static" / "apercu_champ_mobile.html").read_text(encoding="utf-8")


def _function(name: str, is_class=False) -> str:
    pattern = rf"^class {name}[^{{]*\{{[\s\S]*?\n\}}\n" if is_class else rf"^(?:async )?function {name}\([^)]*\)\{{[\s\S]*?\n\}}\n"
    match = re.search(pattern, APERCU, re.M)
    assert match, name
    return match.group(0)


FAKE_DOM = """
class El {
  constructor(tag){ this.tag = tag; this.children = []; this.textContent = ''; this.className = ''; this.href = null; this.listeners = {}; this._html = '';
                    this.classList = { add: c => (El.body[c] = true) }; }
  set innerHTML(v){ this._html = v; if (v === '') this.children = []; }
  get innerHTML(){ return this._html; }
  appendChild(c){ this.children.push(c); }
  addEventListener(type, fn){ this.listeners[type] = fn; }
}
El.body = {};
const els = {};
const document = {
  getElementById: id => (els[id] = els[id] || new El('div')),
  createElement: tag => new El(tag),
  querySelector: sel => (els[sel] = els[sel] || new El('div')),
  body: { classList: { add: c => { El.body[c] = true; } } },
};
const location = { reload: () => { El.reloaded = true; } };
"""


def _load(scenario: dict):
    """Exécute loadFieldData avec un FIELD_ID / TOKEN et un fetch simulés ; retourne ce qui a été affiché."""
    script = FAKE_DOM + f"""
const API_BASE = '';
let FIELD_ID = {json.dumps(scenario.get('field_id'))}, TOKEN = {json.dumps(scenario.get('token'))};
const calls = [];
const useDemoData = () => calls.push('demo'), useAnalysis = a => calls.push('analysis:' + a.id), updateSourceBadge = () => calls.push('badge');
{_function('describeApiError')}
{_function('LoadError', is_class=True)}
{_function('showLoadError')}
{_function('loadFieldData')}
const responses = {json.dumps(scenario.get('responses', []))};
globalThis.fetch = async (url) => {{
  const r = responses.shift();
  if (r === 'network') throw new TypeError('Failed to fetch');
  return {{ ok: r.status < 400, status: r.status, json: async () => r.body }};
}};
loadFieldData().then(loaded => {{
  const actions = document.getElementById('load-error-actions').children.map(a => a.tag + ':' + a.textContent + ':' + (a.href || ''));
  console.log(JSON.stringify({{ loaded, calls, error: !!El.body['has-load-error'],
    title: document.getElementById('load-error-title').textContent, text: document.getElementById('load-error-text').textContent, actions,
    fieldTitle: document.getElementById('.field-title').textContent }}));
}});
"""
    return json.loads(subprocess.run([NODE, "-e", script], capture_output=True, text=True, check=True).stdout)


FIELD = {"status": 200, "body": {"name": "Mon champ", "crop": "Orge", "area_ha": 3.2}}
OK_ANALYSES = {"status": 200, "body": [{"id": 5, "result": {"label_grid": {"rows": 1, "cols": 1, "data": [[0]]}}}]}
NO_ANALYSIS = {"status": 200, "body": []}


def test_opening_the_page_without_a_field_is_an_explicit_demo():
    out = _load({"field_id": None, "token": None})
    assert out["loaded"] is True and out["calls"] == ["demo", "badge"] and out["error"] is False


def test_missing_session_shows_a_login_message_instead_of_a_fake_field():
    out = _load({"field_id": "7", "token": None})
    assert out["loaded"] is False and out["error"] is True and out["calls"] == []          # aucune démo
    assert out["title"] == "Connexion nécessaire" and out["actions"] == ["a:Se connecter:onboarding_mobile.html"]
    assert out["fieldTitle"] == ""                                                         # le nom d'un faux champ n'est pas écrit


@pytest.mark.parametrize("responses,title,action", [
    ([{"status": 401, "body": {}}, {"status": 401, "body": {}}], "Session expirée", "a:Se reconnecter:onboarding_mobile.html"),
    ([{"status": 404, "body": {}}, {"status": 404, "body": {}}], "Champ introuvable", "a:Voir mes champs:onboarding_mobile.html"),
    (["network", "network"], "Serveur injoignable", "button:Réessayer:"),
])
def test_each_failure_has_its_own_clear_message_and_action(responses, title, action):
    out = _load({"field_id": "7", "token": "tok", "responses": responses})
    assert out["loaded"] is False and out["error"] is True and out["calls"] == []
    assert out["title"] == title and out["actions"] == [action.replace("button:", "button:")]


def test_server_error_message_is_shown_to_the_user():
    body = {"detail": {"error": "x", "detail": "Base en panne", "message": "Base en panne"}}
    out = _load({"field_id": "7", "token": "tok", "responses": [{"status": 500, "body": body}, {"status": 500, "body": body}]})
    assert out["error"] is True and "problème" in out["title"] and out["text"] == "Base en panne" and out["actions"] == ["button:Réessayer:"]


def test_failure_of_the_analyses_request_alone_is_also_an_error_not_a_demo():
    out = _load({"field_id": "7", "token": "tok", "responses": [FIELD, {"status": 500, "body": {}}]})
    assert out["error"] is True and out["calls"] == []


def test_real_field_is_displayed_with_its_latest_map_analysis():
    out = _load({"field_id": "7", "token": "tok", "responses": [FIELD, OK_ANALYSES]})
    assert out["loaded"] is True and out["error"] is False and out["calls"] == ["analysis:5", "badge"]
    assert out["fieldTitle"] == "Mon champ"


def test_real_field_without_analysis_shows_the_labelled_demo_with_its_real_name():
    out = _load({"field_id": "7", "token": "tok", "responses": [FIELD, NO_ANALYSIS]})
    assert out["loaded"] is True and out["calls"] == ["demo", "badge"] and out["fieldTitle"] == "Mon champ"


def test_page_start_stops_when_loading_failed():
    assert "if(!loaded) return;" in APERCU


def test_offline_simulation_tool_is_hidden_unless_debug():
    assert 'id="offline-toggle" hidden' in APERCU and 'id="offline-banner" hidden' in APERCU
    assert "new URLSearchParams(location.search).has('debug')" in APERCU
    assert "[hidden]{ display:none !important; }" in APERCU
