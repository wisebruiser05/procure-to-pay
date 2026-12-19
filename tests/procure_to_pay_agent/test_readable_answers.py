"""The agent's answers on the Ask page must be easy to read: the free model writes narrow and thin spaces and
non-breaking hyphens ('than 0.01', 'an EXCEPTION'), which run words together on screen, and it
writes markdown (**bold**, lists). The page shows plain spaces, real bold and lists, and policy rules as labels."""

from markupsafe import Markup

from procure_to_pay_agent.agent_app.formatting import cite_label, readable_answer

SIGN = '<span class="sect">§</span>'  # drawn so it cannot be read as an S ("SAP-5.1")


def test_odd_spaces_and_hyphens_from_the_model_become_plain_ones():
    shown = readable_answer("no more than 0.01 (AP‑5.1), routed as an EXCEPTION now")
    assert "than 0.01" in shown and "an EXCEPTION now" in shown
    assert not any(character in shown for character in " ‑  ")


def test_policy_rules_are_shown_as_labels_with_their_section_sign():
    shown = readable_answer("Within 2% (ap-policy.pdf §AP-4.1). Arithmetic is checked (AP-5.1); see §AP-7.3.")
    assert f'<span class="cite">ap-policy.pdf {SIGN}AP-4.1</span>' in shown
    assert f'<span class="cite">{SIGN}AP-5.1</span>' in shown and f'<span class="cite">{SIGN}AP-7.3</span>' in shown
    assert shown.count("§") == 3


def test_bold_lists_and_paragraphs_are_shown_as_such():
    shown = readable_answer("Two invoices are on hold:\n\n- **GFP-INV-3301**: no goods receipt\n- SCB-10479: price\n\nAsk again later.")
    assert "<strong>GFP-INV-3301</strong>" in shown
    assert shown.count("<li>") == 2 and "<ul>" in shown
    assert shown.count("<p>") == 2


def test_nothing_the_model_writes_can_become_html():
    shown = readable_answer('<script>alert("x")</script> **<b>bold</b>**')
    assert "<script>" not in shown and "&lt;script&gt;" in shown and "<b>" not in shown
    assert isinstance(shown, Markup)


def test_text_after_a_list_stays_after_it():
    shown = readable_answer("On hold:\n- GFP-INV-3301\n- SCB-10479\nBoth wait for goods.")
    assert shown.index("On hold") < shown.index("<ul>") < shown.index("Both wait")


def test_every_rule_label_draws_the_section_sign_so_it_is_not_read_as_an_s():
    assert cite_label("ap-policy.pdf §AP-5.1") == f"ap-policy.pdf {SIGN}AP-5.1"
    assert cite_label("contract-ironclad.pdf §3.1") == f"contract-ironclad.pdf {SIGN}3.1"
    assert cite_label("<b>§</b>") == f"&lt;b&gt;{SIGN}&lt;/b&gt;"  # everything else stays plain text
