//! The token that the gateway requires.

use std::fs;
use std::io;
use std::path::{Path, PathBuf};

use super::Environment;

const TOKEN: &str = "HACHI_GATEWAY_API_TOKEN";
const TOKEN_FILE: &str = "HACHI_GATEWAY_API_TOKEN_FILE";

/// Read the token from the places where the gateway looks for it, in its order.
///
/// `configuration` is Hachi's own folder for settings. The gateway adds what the `.env` file in
/// it sets to its environment, and writes `~/.hachi/gateway-token` on its first start. The app
/// never makes a token up, because past conversations belong to the token they were started with.
pub fn read_token(
    environment: &Environment,
    home: &Path,
    configuration: &Path,
) -> io::Result<String> {
    let saved = fs::read_to_string(configuration.join(".env")).unwrap_or_default();
    let setting = |name: &str| {
        let value = environment
            .get(name)
            .cloned()
            .or_else(|| read_setting(&saved, name))?;
        let value = value.trim();
        (!value.is_empty()).then(|| value.to_owned())
    };
    if let Some(token) = setting(TOKEN) {
        return Ok(token);
    }
    let file = setting(TOKEN_FILE)
        .map_or_else(|| home.join(".hachi").join("gateway-token"), PathBuf::from);
    Ok(fs::read_to_string(file)?.trim().to_owned())
}

/// Return the value of a `NAME=value` line.
fn read_setting(settings: &str, name: &str) -> Option<String> {
    let value = settings.lines().find_map(|line| {
        let line = line.trim();
        let (found, value) = line
            .strip_prefix("export ")
            .unwrap_or(line)
            .split_once('=')?;
        (found.trim() == name).then(|| value.trim())
    })?;
    let unquoted = ['"', '\'']
        .into_iter()
        .find_map(|quote| value.strip_prefix(quote)?.strip_suffix(quote));
    Some(unquoted.unwrap_or(value).to_owned())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_token_comes_from_the_same_places_as_in_the_gateway() {
        let home = tempfile::tempdir().unwrap();
        let named = home.path().join("named");
        fs::create_dir(home.path().join(".hachi")).unwrap();
        fs::write(home.path().join(".hachi/gateway-token"), "saved\n").unwrap();
        fs::write(&named, "from a file\n").unwrap();
        let mut environment = Environment::new();

        assert_eq!(
            read_token(&environment, home.path(), home.path()).unwrap(),
            "saved"
        );
        environment.insert(
            "HACHI_GATEWAY_API_TOKEN_FILE".into(),
            named.display().to_string(),
        );
        assert_eq!(
            read_token(&environment, home.path(), home.path()).unwrap(),
            "from a file"
        );
        fs::write(
            home.path().join(".env"),
            "A=b\nexport HACHI_GATEWAY_API_TOKEN=\"in .env\"\n",
        )
        .unwrap();
        assert_eq!(
            read_token(&environment, home.path(), home.path()).unwrap(),
            "in .env"
        );
        environment.insert("HACHI_GATEWAY_API_TOKEN".into(), " direct ".into());
        assert_eq!(
            read_token(&environment, home.path(), home.path()).unwrap(),
            "direct"
        );
    }
}
