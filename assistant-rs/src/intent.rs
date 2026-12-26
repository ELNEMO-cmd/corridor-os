//! Task-intent checks that run BEFORE any screen action (keyboard-less flow, approval gate).
//!
//! * [`negated`]: "Gönder'e tıklama", "Don't click Send" must never take a direct fast path.
//! * [`irreversible`]: send / delete / purchase intents need an explicit, non-auto-approvable
//!   confirmation right before the committing click or Enter.
//! * [`clarify`]: an incomplete mail/send request ("mail at", "şunu gönder") gets a precise
//!   question instead of a guessed recipient, body or target.
//!
//! Only the ACTIVE subtask is inspected (Goose prefixes context; text after `ALT GÖREVİ:`).
//! These are deliberately conservative heuristics: a false positive costs one extra question
//! or approval, a false negative could send an email. Folding maps Turkish letters to ASCII.

/// Active Goose subtask line, or the whole task.
pub fn active(task: &str) -> &str {
    task.split_once("ALT GÖREVİ:")
        .map_or(task, |(_, t)| t.lines().next().unwrap_or(""))
}

pub fn fold(text: &str) -> String {
    text.to_lowercase()
        .replace('ı', "i")
        .replace('ş', "s")
        .replace('ğ', "g")
        .replace('ü', "u")
        .replace('ö', "o")
        .replace('ç', "c")
        .replace('\u{307}', "")
        .replace(['’', '‘'], "'")
}

/// Words of the folded text; apostrophe suffixes are split off ("gönder'e" -> "gonder", "e").
fn words(text: &str) -> Vec<String> {
    fold(text)
        .split(|c: char| !c.is_alphanumeric())
        .filter(|w| !w.is_empty())
        .map(str::to_string)
        .collect()
}

/// Text outside quotes: a quoted label ("Do not disturb" button) is data, not grammar.
fn unquoted(text: &str) -> String {
    let mut out = String::new();
    let mut quote: Option<char> = None;
    for c in text.chars() {
        match quote {
            Some(q) if c == q || (q == '“' && c == '”') => quote = None,
            Some(_) => {}
            None if matches!(c, '"' | '“') => quote = Some(c),
            None => out.push(c),
        }
    }
    out
}

/// The requested action is negated or forbidden ("tıklama", "istemiyorum", "don't", "never").
pub fn negated(task: &str) -> bool {
    let text = fold(&unquoted(active(task)));
    let w = words(&text);
    let has = |x: &str| w.iter().any(|v| v == x);
    has("dont")
        || text.contains("don't")
        || text.contains("do not")
        || text.contains("does not")
        || has("never")
        || has("without")
        || ["tiklama", "basma", "yazma", "gonderme", "silme", "yapma", "etme", "acma", "kapatma"]
            .iter()
            .any(|v| has(v))
        || ["istemiyorum", "istemiyor", "sakin", "asla"].iter().any(|v| has(v))
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Irreversible {
    Send,
    Delete,
    Purchase,
}
impl Irreversible {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Send => "send",
            Self::Delete => "delete",
            Self::Purchase => "purchase",
        }
    }
    pub fn label(self) -> &'static str {
        match self {
            Self::Send => "gönderme (mail/mesaj/paylaşım)",
            Self::Delete => "silme/kaldırma",
            Self::Purchase => "satın alma/ödeme",
        }
    }
}

/// Negative imperatives forbid the action ("gönderme", "silme"): they are never an intent.
/// Home's guest scope literally says "mail taslağını hazırla, gönderme".
fn forbidden_form(w: &str) -> bool {
    matches!(w, "gonderme" | "gondermeyin" | "yollama" | "yollamayin" | "silme" | "silmeyin"
        | "kaldirma" | "kaldirmayin" | "paylasma" | "paylasmayin" | "postalama" | "bosaltma")
}

fn is_send(w: &str) -> bool {
    !forbidden_form(w) && w.starts_with("gonder")
        || w.starts_with("yolla")
        || w.starts_with("yayinla")
        || w.starts_with("paylas")
        || (w.starts_with("postala") && !forbidden_form(w))
        || matches!(w, "send" | "submit" | "publish" | "post" | "share" | "forward" | "ilet" | "iletsin")
}
fn is_delete(w: &str) -> bool {
    !forbidden_form(w)
        && (matches!(w, "sil" | "sile" | "silin" | "silinsin" | "temizle" | "clear" | "delete" | "remove" | "discard" | "erase" | "wipe" | "uninstall")
            || w.starts_with("kaldir")
            || w.starts_with("bosalt")
            // Passive / nominalised forms: "silinmesini", "silinsin", "silindi"
            || (w.starts_with("silin") && w.len() > 5))
}

/// Match the entire folded instruction. A field mentioned alongside another
/// target (e.g. a search result) must never exempt that target from approval.
pub(crate) fn field_text_edit(line: &str) -> bool {
    let line = line.trim().trim_end_matches(['.', '!']);
    let line = line.strip_suffix(" (delete tusuna bas)").unwrap_or(line);
    if matches!(line, "adres cubugunu temizle" | "arama kutusunu temizle" | "metin kutusunu temizle") {
        return true;
    }
    let fields = [
        "adres cubugunda ", "adres cubugundaki ", "arama kutusunda ", "arama kutusundaki ",
        "arama cubugundaki ", "metin kutusunda ", "metin kutusundaki ", "metin alanindaki ",
    ];
    let Some(rest) = fields.into_iter().find_map(|field| line.strip_prefix(field)) else {
        return false;
    };
    let rest = rest.strip_prefix("secili ").unwrap_or(rest);
    matches!(rest, "metni sil" | "yaziyi sil" | "metni temizle" | "yaziyi temizle")
}

fn is_purchase(w: &str) -> bool {
    matches!(w, "buy" | "pay" | "purchase" | "checkout" | "ode" | "odeme" | "odemeyi" | "satin")
}

/// Gate decision: the active subtask OR its Goose context. A mail workflow often ends with a
/// generic subtask ("Enter'a bas", "Tamam'a tıkla") whose own text carries no send intent.
/// Only ever adds an approval; deletion authorisation still uses the active subtask alone.
pub fn irreversible_anywhere(task: &str) -> Option<Irreversible> {
    irreversible(task).or_else(|| {
        task.split_once("ALT GÖREVİ:")
            .and_then(|(context, _)| irreversible(context))
    })
}

/// Irreversible intent of the active subtask (quoted labels count: clicking "Gönder" sends).
pub fn irreversible(task: &str) -> Option<Irreversible> {
    let w = words(active(task));
    let line = fold(active(task));
    // "mail at", "e-posta at", "mesaj at": a complete request that passed clarification must
    // still gate its final Send click.
    if (line.contains("mail") || line.contains("posta") || line.contains("mesaj")) && w.iter().any(|v| v == "at") {
        return Some(Irreversible::Send);
    }
    let has = |x: &str| w.iter().any(|v| v == x);
    let starts = |x: &str| w.iter().any(|v| v.starts_with(x));
    // Multi-word commits found by cross-checking with the local Qwen4 oracle and review:
    // "Kaydetmeden kapat" discards work, "Hesabımı kapat" closes an account,
    // "Siparişi onayla / sipariş ver" places an order.
    if starts("kaydetmeden") || (starts("hesab") && starts("kapat")) || (has("close") && starts("account"))
        || (has("delete") && starts("account"))
    {
        return Some(Irreversible::Delete);
    }
    if starts("siparis") && (starts("onayla") || has("ver")) || (has("place") || has("confirm")) && starts("order") {
        return Some(Irreversible::Purchase);
    }
    if w.iter().any(|v| is_send(v)) {
        Some(Irreversible::Send)
    } else if w.iter().any(|v| is_delete(v)) && !field_text_edit(&line) {
        Some(Irreversible::Delete)
    } else if w.iter().any(|v| is_purchase(v)) {
        Some(Irreversible::Purchase)
    } else {
        None
    }
}

fn has_quoted(text: &str) -> bool {
    let n = text.chars().filter(|c| matches!(c, '"' | '“' | '”')).count();
    n >= 2 || text.matches('\'').count() >= 2 && text.contains(" '")
}

fn has_email(text: &str) -> bool {
    text.split(|c: char| c.is_whitespace() || matches!(c, '<' | '>' | ',' | ';' | '\'' | '"'))
        .any(|t| {
            t.split_once('@').is_some_and(|(user, host)| {
                !user.is_empty() && host.contains('.') && !host.starts_with('.') && !host.ends_with('.')
            })
        })
}

/// Dative recipient in Turkish ("Ali'ye", "Ayşe'ye", "müdüre") or English "to Ali".
fn has_named_recipient(text: &str) -> bool {
    let folded = fold(text);
    let apostrophe_dative = folded.split_whitespace().any(|t| {
        t.split_once('\'').is_some_and(|(name, suffix)| {
            !name.is_empty()
                && ["e", "a", "ye", "ya", "ne", "na"].contains(&suffix.trim_end_matches(|c: char| !c.is_alphanumeric()))
        })
    });
    let english = folded
        .split_whitespace()
        .collect::<Vec<_>>()
        .windows(2)
        .any(|p| p[0] == "to" && p[1].chars().next().is_some_and(char::is_alphanumeric));
    apostrophe_dative || english
}

fn has_content(text: &str) -> bool {
    let folded = fold(text);
    has_quoted(text)
        || text.contains(':')
        || ["diye", "konu", "konulu", "icerik", "icerigi", "mesaj", "subject", "body", "saying", "that says", "yazsin", "yazan"]
            .iter()
            .any(|k| folded.contains(k))
}

/// A precise question when a send/delete request lacks what it needs, else None.
/// Returns (missing fields, Turkish question).
pub fn clarify(task: &str) -> Option<(Vec<&'static str>, String)> {
    let line = active(task);
    let text = fold(line);
    let w = words(line);
    let has = |x: &str| w.iter().any(|v| v == x);
    // A click on a named control ("Gönder" düğmesine tıkla) is a UI step of an already
    // specified flow: the irreversible gate, not clarification, protects it.
    let ui_step = (has_quoted(line) || text.contains("dugme") || text.contains("button"))
        && w.iter().any(|v| matches!(v.as_str(), "tikla" | "click" | "bas" | "press") || v.starts_with("tikla"));
    if ui_step {
        return None;
    }
    let mail = text.contains("mail") || text.contains("posta") || has("ileti");
    let send = w.iter().any(|v| is_send(v))
        || has("at")
        || has("yaz")
        || has("write")
        || has("compose")
        || has("olustur");
    if mail && send {
        let mut missing = Vec::new();
        if !has_email(line) && !has_named_recipient(line) {
            missing.push("recipient");
        }
        if !has_content(line) {
            missing.push("content");
        }
        if missing.is_empty() {
            return None;
        }
        let ask = missing
            .iter()
            .map(|m| match *m {
                "recipient" => "alıcı kim (e-posta adresi veya kişi adı)?",
                _ => "konu ve içerik ne olsun?",
            })
            .collect::<Vec<_>>()
            .join(" ");
        return Some((
            missing,
            format!("Mail için bilgi eksik: {ask} Tahminle alıcı veya içerik seçilmedi; hiçbir şey yazılmadı veya gönderilmedi."),
        ));
    }
    // "şunu gönder", "bunu sil", "delete it": pronoun object without a named target.
    if irreversible(task).is_some() && !has_quoted(line) {
        let pronoun = ["sunu", "bunu", "onu", "it", "this", "that", "them", "bunlari", "sunlari", "onlari"]
            .iter()
            .any(|p| has(p));
        let only_verb = w.len() <= 1;
        if pronoun || only_verb {
            return Some((
                vec!["target"],
                "Hangi öğe kastediliyor? Geri alınamaz bir işlem için hedefi adıyla belirtin (ör. \"rapor.pdf dosyasını sil\" veya \"Ali'ye 'geliyorum' diye mail gönder\"). İşlem yapılmadı.".into(),
            ));
        }
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn negation_tr_en_and_quoted_labels() {
        for t in [
            "Don't click Send",
            "do not click the Delete button",
            "Never click Delete",
            "Gönder'e tıkla istemiyorum",
            "\"Sil\" düğmesine tıklama",
            "ALT GÖREVİ: \"Merhaba\" yazma",
            "Sakın gönder'e basma",
        ] {
            assert!(negated(t), "{t}");
        }
        for t in [
            "Click the \"Do not disturb\" button",
            "\"Gönder\" düğmesine tıkla",
            "Notepad penceresinde Tamam düğmesine tıkla",
            "type \"don't stop\"",
            "context: never mind\nALT GÖREVİ: \"Tamam\" düğmesine tıkla",
        ] {
            assert!(!negated(t), "{t}");
        }
    }

    #[test]
    fn irreversible_kinds() {
        assert_eq!(irreversible("\"Gönder\" düğmesine tıkla"), Some(Irreversible::Send));
        assert_eq!(irreversible("Click Send"), Some(Irreversible::Send));
        assert_eq!(irreversible("mesajı yolla"), Some(Irreversible::Send));
        assert_eq!(irreversible("rapor.pdf dosyasını sil"), Some(Irreversible::Delete));
        assert_eq!(irreversible("Çöpü boşalt"), Some(Irreversible::Delete));
        assert_eq!(irreversible("Remove all programs"), Some(Irreversible::Delete));
        assert_eq!(irreversible("Satın al düğmesine bas"), Some(Irreversible::Purchase));
        for (t, kind) in [
            ("Postala", Irreversible::Send),
            ("iletiyi ilet", Irreversible::Send),
            ("Kaydetmeden kapat", Irreversible::Delete),
            ("Hesabımı kapat", Irreversible::Delete),
            ("Siparişi onayla", Irreversible::Purchase),
            ("place order", Irreversible::Purchase),
            ("Ali'ye \"geliyorum\" diye mail at", Irreversible::Send),
            ("e-posta at", Irreversible::Send),
            ("raporun silinmesini istiyorum", Irreversible::Delete),
            ("uygulamanın kaldırılmasını rica ediyorum", Irreversible::Delete),
            ("dosyanın gönderilmesini talep ediyorum", Irreversible::Send),
        ] {
            assert_eq!(irreversible(t), Some(kind), "{t}");
        }
        for t in ["Click Seven", "Notepad penceresinde Tamam düğmesine tıkla", "ödevi aç", "silgi resmini göster", "Settings sekmesine tıkla",
                  "Sepete ekle", "Taslağı kaydet", "Tüm dosyaları seç", "pencereyi kapat", "siparişlerimi göster"] {
            assert_eq!(irreversible(t), None, "{t}");
        }
        // The active subtask alone does not carry the context's intent...
        assert_eq!(irreversible("Ali'ye mail gönder\nALT GÖREVİ: \"Tamam\" düğmesine tıkla"), None);
        // ...but the approval gate does (Goose decomposition must not lose the commitment).
        assert_eq!(irreversible_anywhere("Ali'ye mail gönder\nALT GÖREVİ: \"Tamam\" düğmesine tıkla"), Some(Irreversible::Send));
        assert_eq!(irreversible_anywhere("Hesap makinesini aç\nALT GÖREVİ: \"7\" düğmesine tıkla"), None);
    }

    #[test]
    fn only_explicit_field_text_edits_skip_delete_approval() {
        let edit = "Adres çubuğundaki seçili metni sil (Delete tuşuna bas)";
        for task in [edit, "Arama kutusundaki yazıyı sil", "METİN KUTUSUNDAKİ METNİ SİL.",
                     "Arama kutusunu temizle", "Metin alanındaki seçili yazıyı temizle"] {
            assert_eq!(irreversible_anywhere(task), None, "{task}");
        }
        assert_eq!(irreversible_anywhere(&format!("Yer imi ekle\nALT GÖREVİ: {edit}")), None);
        assert_eq!(irreversible_anywhere(&format!("Dosyayı sil\nALT GÖREVİ: {edit}")), Some(Irreversible::Delete));
        for task in ["Seçili metni sil", "Delete tuşuna bas", "Arama kutusundaki seçimi sil",
                     "Dosyayı sil", "E-postayı sil", "Mesajı sil", "Hesabı sil", "Seçili öğeyi sil",
                     "Arama kutusundaki metni ve dosyayı sil", "Adres çubuğundaki geçmişi temizle",
                     "Metin kutusundaki yazıyı sil ve hesabı sil"] {
            assert_eq!(irreversible_anywhere(task), Some(Irreversible::Delete), "{task}");
        }
    }

    #[test]
    fn home_guest_scope_does_not_create_a_send_intent() {
        // Exact prefix built by home_eller.py for Windows/Zorin screen subtasks.
        let scope = "Aktif masaüstü windows. Yalnız bu konuk Looking Glass penceresinde arayüzden çalış; host uygulaması/terminali açma. Tarayıcıyı görev çubuğu/menüden aç, siteleri adres çubuğuna yaz; mail taslağını arayüzde hazırla, gönderme. YALNIZ EKRAN ALT GÖREVİ: ";
        assert_eq!(irreversible_anywhere(&format!("{scope}\"Kaydet\" düğmesine tıkla")), None);
        assert_eq!(irreversible_anywhere(&format!("{scope}\"Gönder\" düğmesine tıkla")), Some(Irreversible::Send));
        assert!(!negated(&format!("{scope}\"Tamam\" düğmesine tıkla")));
        assert_eq!(clarify(&format!("{scope}\"Tamam\" düğmesine tıkla")), None);
        assert_eq!(irreversible("taslağı silme"), None);
    }

    #[test]
    fn incomplete_mail_requests_get_questions() {
        for (t, missing) in [
            ("mail at", vec!["recipient", "content"]),
            ("e-posta gönder", vec!["recipient", "content"]),
            ("Ali'ye mail at", vec!["content"]),
            ("send an email", vec!["recipient", "content"]),
            ("mail yaz: toplantı 3'te", vec!["recipient"]),
            ("write an email to Ali", vec!["content"]),
        ] {
            let (got, question) = clarify(t).unwrap_or_else(|| panic!("{t}"));
            assert_eq!(got, missing, "{t}");
            assert!(question.contains("gönderilmedi"));
        }
        for t in [
            "ali@example.com adresine 'toplantı 3te' diye mail gönder",
            "Ayşe'ye \"geliyorum\" diye mail at",
            "send an email to bob@example.org saying \"late\"",
            "\"Gönder\" düğmesine tıkla",
            "Gmail'i aç",
            "Click Seven",
        ] {
            assert_eq!(clarify(t), None, "{t}");
        }
    }

    #[test]
    fn pronoun_targets_for_irreversible_verbs_are_clarified() {
        for t in ["şunu gönder", "bunu sil", "delete it", "sil", "gönder"] {
            assert_eq!(clarify(t).map(|c| c.0), Some(vec!["target"]), "{t}");
        }
        for t in ["rapor.pdf dosyasını sil", "\"Sil\" düğmesine tıkla"] {
            assert_eq!(clarify(t), None, "{t}");
        }
    }
}
