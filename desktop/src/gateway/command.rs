//! Finding the Hachi to start.

use std::env;
use std::path::{Path, PathBuf};

use super::Environment;

/// A program, with the arguments that come before Hachi's own.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct HachiCommand {
    /// The program to run.
    pub program: PathBuf,
    /// What it needs before a Hachi command such as `serve`.
    pub arguments: Vec<String>,
}

/// Find Hachi: the one inside the app, else the one of a checkout, else one on `PATH`.
pub fn find_hachi(
    resources: &Path,
    checkout: Option<&Path>,
    environment: &Environment,
) -> Option<HachiCommand> {
    let bundled = if cfg!(windows) {
        "python/python.exe"
    } else {
        "python/bin/python3"
    };
    let developed = if cfg!(windows) {
        ".venv/Scripts/python.exe"
    } else {
        ".venv/bin/python"
    };
    let python = [
        Some(resources.join(bundled)),
        checkout.map(|root| root.join(developed)),
    ]
    .into_iter()
    .flatten()
    .find(|path| path.is_file());
    if let Some(program) = python {
        // -I keeps Python from importing a module that lies in the working directory, and from
        // reading its own environment variables, so UTF-8 has to be asked for here.
        let arguments = ["-I", "-X", "utf8", "-m", "hachi"]
            .map(str::to_owned)
            .to_vec();
        return Some(HachiCommand {
            program: without_verbatim_prefix(&program),
            arguments,
        });
    }
    let name = if cfg!(windows) { "hachi.exe" } else { "hachi" };
    env::split_paths(environment.get("PATH")?)
        .map(|folder| folder.join(name))
        .find(|path| path.is_file())
        .map(|program| HachiCommand {
            program,
            arguments: Vec::new(),
        })
}

/// Return a Windows path in its usual form, because Python can't find its modules from `\\\\?\\C:`.
fn without_verbatim_prefix(path: &Path) -> PathBuf {
    path.to_str()
        .and_then(|text| text.strip_prefix(r"\\?\"))
        .filter(|text| !text.starts_with("UNC"))
        .map_or_else(|| path.to_owned(), PathBuf::from)
}

#[cfg(all(test, unix))]
mod tests {
    use std::fs;

    use super::*;

    #[test]
    fn a_verbatim_windows_path_gets_its_usual_form() {
        let usual = |path: &str| without_verbatim_prefix(Path::new(path));

        assert_eq!(
            usual(r"\\?\C:\Hachi\python.exe"),
            Path::new(r"C:\Hachi\python.exe")
        );
        assert_eq!(usual(r"\\?\UNC\server\x"), Path::new(r"\\?\UNC\server\x"));
        assert_eq!(usual("/usr/bin/python3"), Path::new("/usr/bin/python3"));
    }

    #[allow(clippy::unwrap_used)]
    fn touch(path: &Path) {
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(path, "").unwrap();
    }

    #[test]
    fn the_hachi_inside_the_app_comes_first_then_the_checkout_then_path() {
        let root = tempfile::tempdir().unwrap();
        let [app, checkout, bin] = ["app", "checkout", "bin"].map(|name| root.path().join(name));
        let environment =
            Environment::from([("PATH".into(), format!("/no/such:{}", bin.display()))]);
        let find = || find_hachi(&app, Some(&checkout), &environment).map(|found| found.program);

        assert_eq!(find(), None);
        touch(&bin.join("hachi"));
        assert_eq!(find(), Some(bin.join("hachi")));
        touch(&checkout.join(".venv/bin/python"));
        assert_eq!(find(), Some(checkout.join(".venv/bin/python")));
        touch(&app.join("python/bin/python3"));
        assert_eq!(find(), Some(app.join("python/bin/python3")));
    }
}
