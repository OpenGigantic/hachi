//! Where an address opens.

use tauri::Url;

/// What the app does with an address that a page wants to open.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Destination {
    /// In the window.
    App,
    /// In a window of its own, such as an attached picture.
    Preview,
    /// In the browser, or in the program for email or calls.
    System,
    /// Nowhere.
    Refused,
}

/// Choose where `address` opens.
///
/// Only the gateway's own pages may load in the app, because its window holds the token.
pub(super) fn choose_destination(address: &Url, gateway: &Url) -> Destination {
    let is_gateway = address.origin() == gateway.origin();
    match address.scheme() {
        "blob" if is_gateway => Destination::Preview,
        "http" | "https" if is_gateway => Destination::App,
        "http" | "https" | "mailto" | "tel" => Destination::System,
        _ => Destination::Refused,
    }
}

#[cfg(test)]
#[allow(clippy::unwrap_used)]
mod tests {
    use super::*;

    #[test]
    fn only_the_gateways_own_pages_open_in_the_app() {
        let gateway = Url::parse("http://127.0.0.1:8787").unwrap();
        let cases = [
            ("http://127.0.0.1:8787/work?tab=1#x", Destination::App),
            ("blob:http://127.0.0.1:8787/5f3c", Destination::Preview),
            ("blob:https://example.com/5f3c", Destination::Refused),
            ("https://example.com/", Destination::System),
            ("mailto:a@example.com", Destination::System),
            ("tel:+123", Destination::System),
            // The same computer, but another program or another name for it.
            ("http://127.0.0.1:9999/", Destination::System),
            ("http://localhost:8787/", Destination::System),
            ("http://127.0.0.1:8787@example.com/", Destination::System),
            ("file:///etc/passwd", Destination::Refused),
            ("javascript:alert(1)", Destination::Refused),
            ("data:text/html,hi", Destination::Refused),
            ("vscode://open", Destination::Refused),
        ];
        for (address, expected) in cases {
            let url = Url::parse(address).unwrap();
            assert_eq!(choose_destination(&url, &gateway), expected, "{address}");
        }
    }
}
