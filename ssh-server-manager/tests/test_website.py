import gzip
import re
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
WEBSITE_HTML = (REPO_ROOT / "website" / "index.html").read_text(encoding="utf-8")


def test_marketing_page_declares_utf8_before_localized_copy():
    assert WEBSITE_HTML.startswith('<meta charset="utf-8">')
    assert '<meta charset="utf-8">' in WEBSITE_HTML[:1024]


def test_public_entry_points_link_to_first_login_and_agent_recovery():
    package = REPO_ROOT / "ssh-server-manager"
    for entry in [REPO_ROOT / "README.md", package / "README.md", package / "README.zh-CN.md"]:
        content = entry.read_text(encoding="utf-8")
        for page in ("installation", "quickstart", "ai-agents", "security", "agent-tasks"):
            assert f"docs/{page}.md" in content, (entry.name, page)
    for script in ("install.sh", "install.ps1"):
        content = (REPO_ROOT / script).read_text(encoding="utf-8")
        for term in ("hoploom doctor --json", "quickstart.md", "hoploom ui", "cookies", "full output"):
            assert term in content
    for entry in (package / "SKILL.md", package / "references/commands.md", package / "docs/cli.md",
                  package / "docs/ai-agents.md", package / "docs/dsh-plugin.md"):
        assert "agent-tasks.md" in entry.read_text(encoding="utf-8")


def test_marketing_page_stays_on_the_simple_paint_path():
    encoded = WEBSITE_HTML.encode()

    # The landing page stays lightweight: no framework or inline SVG; the map
    # uses one small canvas asset and product screenshots load lazily.
    assert len(encoded) <= 90_000
    assert len(gzip.compress(encoded, compresslevel=9, mtime=0)) <= 21_000
    assert "backdrop-filter" not in WEBSITE_HTML
    assert "color-mix(" not in WEBSITE_HTML
    assert "<svg" not in WEBSITE_HTML


def test_marketing_page_does_not_intercept_context_menu():
    assert "contextmenu" not in WEBSITE_HTML


def test_marketing_page_has_copyable_agent_prompt():
    assert 'id="agentInstallCommand"' in WEBSITE_HTML
    assert 'id="copyAgentCommand"' in WEBSITE_HTML
    assert "navigator.clipboard.writeText(text)" in WEBSITE_HTML


def test_marketing_page_leads_with_the_human_agent_workflow():
    hero = WEBSITE_HTML.split('<section class="hero"', 1)[1].split("</section>", 1)[0]

    assert "Human + Agent SSH workspace" in hero
    assert "signal path" in hero
    assert "for every host." in hero
    # The hero sells observable context and local secret boundaries.
    assert "context" in hero
    assert "vault" in hero
    # It routes to the three things a visitor can do next: read, install, try.
    assert 'href="docs/quickstart.html"' in hero
    assert 'href="docs/scenarios.html"' in hero
    for task in ("personal hosts", "GPU node", "bastion", "个人主机", "GPU 节点", "跳板机"):
        assert task in hero
    assert "open-agent-dialog" in hero
    assert 'href="#demo"' in hero


def test_marketing_page_is_bilingual_throughout():
    # Every section a visitor reads carries both languages; the demo shell is
    # sample data and stays English.
    for marker in ('<section class="hero"', 'class="demo-intro"', '<section class="features"', '<section class="cta"'):
        section = WEBSITE_HTML.split(marker, 1)[1].split("</section>", 1)[0]
        assert 'lang="en"' in section, marker
        assert 'lang="zh-CN"' in section, marker

    dialog = WEBSITE_HTML.split("<dialog", 1)[1].split("</dialog>", 1)[0]
    assert 'lang="en"' in dialog
    assert 'lang="zh-CN"' in dialog

    assert 'id="langToggle"' in WEBSITE_HTML
    assert 'localStorage.setItem("ssm-lang"' in WEBSITE_HTML


def test_marketing_page_is_an_interactive_product_demo():
    views = set(re.findall(r'data-demo-view="([^"]+)"', WEBSITE_HTML))
    panels = set(re.findall(r'data-demo-panel="([^"]+)"', WEBSITE_HTML))

    assert views == panels == {"workspace", "connections", "tags", "skills", "credentials"}
    assert 'id="demoShell"' in WEBSITE_HTML
    assert 'id="demoConnectionRows"' in WEBSITE_HTML
    assert 'id="demoFileRows"' in WEBSITE_HTML
    assert 'id="tagCreateForm"' in WEBSITE_HTML
    # v0.5.0 visuals: per-tag categorical colors and the accent switcher
    assert 'id="demoAccentButton"' in WEBSITE_HTML
    assert "function tagHue" in WEBSITE_HTML
    for hue in range(6):
        assert f".tg-{hue}" in WEBSITE_HTML
    assert 'id="agentDialog"' in WEBSITE_HTML


def test_marketing_page_has_the_semantic_observation_map():
    assert 'id="semanticMap"' in WEBSITE_HTML
    assert 'id="semanticCanvas"' in WEBSITE_HTML
    assert WEBSITE_HTML.count('data-flow-step=') == 4
    assert '<svg' not in WEBSITE_HTML
    assert (REPO_ROOT / "website/assets/semantic-map.css").is_file()
    assert (REPO_ROOT / "website/assets/semantic-map.js").is_file()


def test_marketing_demo_shows_host_scoped_skill_workflow():
    assert "＋ Assign skills" in WEBSITE_HTML
    assert 'data-edit-host-skills="' in WEBSITE_HTML
    assert 'id="workspaceSkills"' in WEBSITE_HTML
    assert "Agent Skills for " in WEBSITE_HTML
    assert 'id="demoSkillLibrary"' in WEBSITE_HTML
    assert "Discover and register reusable skills" in WEBSITE_HTML
    assert "data-register-skill" in WEBSITE_HTML
    assert "yulab-gpu-node" in WEBSITE_HTML


def test_language_switch_does_not_hide_the_document_root():
    assert '\n  [lang="zh-CN"] { display: none; }' not in WEBSITE_HTML
    assert 'body [lang="zh-CN"] { display: none; }' in WEBSITE_HTML
    assert 'root.lang = "zh-CN"' in WEBSITE_HTML


def test_marketing_page_uses_clearly_labeled_sample_data():
    host_block = WEBSITE_HTML.split("var initialHosts = [", 1)[1].split("];", 1)[0]

    assert host_block.count('{ id: "') == 11
    assert "Sample data" in WEBSITE_HTML
    assert "Nothing connects to a real machine." in WEBSITE_HTML


def test_marketing_page_defaults_to_the_product_teal():
    # The shipped product default is teal; the page leads with the same choice
    # (Indigo survives only as a demo switcher option).
    assert "--accent: #45b8ab" in WEBSITE_HTML
    assert "--on-accent" in WEBSITE_HTML
    assert "shadow-glow" not in WEBSITE_HTML
    assert "background-clip: text" not in WEBSITE_HTML
    demo_accents = WEBSITE_HTML.split("var demoAccents = [", 1)[1].split("];", 1)[0]
    assert demo_accents.startswith('["Teal"')


def test_marketing_page_footer_version_tracks_the_package():
    init = (REPO_ROOT / "ssh-server-manager/scripts/ssh_server_manager/__init__.py").read_text(encoding="utf-8")
    version = re.search(r'__version__\s*=\s*"([^"]+)"', init).group(1)
    assert f"v{version}" in WEBSITE_HTML




def test_marketing_page_shows_all_shipped_views_without_real_state():
    screens = set(re.findall(r'data-product-screen="([a-z-]+)"', WEBSITE_HTML))
    assert screens == {"hosts", "host-details", "files", "tags", "skills", "credentials"}
    assert 'loading="lazy"' in WEBSITE_HTML
    assert "fictional acceptance data" in WEBSITE_HTML
    for screen in screens:
        assert (REPO_ROOT / "website" / "assets" / f"ui-{screen}.png").is_file()
