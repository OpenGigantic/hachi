//! Telling the gateway apart from other programs on the same port.

use std::net::{Ipv4Addr, SocketAddr, TcpStream};
use std::time::Duration;

use serde::Deserialize;

const TIMEOUT: Duration = Duration::from_secs(2);

/// What listens on a port of this computer.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Occupant {
    /// The port is free.
    Nothing,
    /// Something that isn't Hachi, or a Hachi that doesn't answer.
    AnotherProgram,
    /// A gateway. `hachi serve` also serves the web UI, and `hachi gateway` only with
    /// `--web-ui`.
    Hachi {
        /// Whether `/` is the web UI.
        serves_web_ui: bool,
    },
}

#[derive(Deserialize)]
struct Health {
    service: String,
}

/// Find out what holds `port`.
pub fn identify_occupant(port: u16) -> Occupant {
    let address = SocketAddr::from((Ipv4Addr::LOCALHOST, port));
    if TcpStream::connect_timeout(&address, TIMEOUT).is_err() {
        return Occupant::Nothing;
    }
    let agent = create_agent();
    let origin = format!("http://{address}");
    let is_hachi = agent
        .get(format!("{origin}/health"))
        .call()
        .and_then(|mut response| response.body_mut().read_json::<Health>())
        .is_ok_and(|health| health.service == "hachi-gateway");
    if !is_hachi {
        return Occupant::AnotherProgram;
    }
    let serves_web_ui = agent.get(&origin).call().is_ok_and(|response| {
        response
            .headers()
            .get("content-type")
            .and_then(|value| value.to_str().ok())
            .is_some_and(|value| value.starts_with("text/html"))
    });
    Occupant::Hachi { serves_web_ui }
}

/// Ask the gateway whether `token` lets you in.
pub fn accepts_token(port: u16, token: &str) -> bool {
    create_agent()
        .get(format!(
            "http://{}:{port}/capabilities",
            Ipv4Addr::LOCALHOST
        ))
        .header("Authorization", format!("Bearer {token}"))
        .call()
        .is_ok()
}

fn create_agent() -> ureq::Agent {
    // A proxy from the environment must not see the token.
    ureq::Agent::config_builder()
        .timeout_global(Some(TIMEOUT))
        .proxy(None)
        .build()
        .into()
}

/// Return the processes of this user that listen on `port`, or `None` if the system can't say.
///
/// A program of another user, or one that a tunnel leads to, could pretend to be Hachi. It must
/// not get the token, and isn't in this list.
#[cfg(target_os = "macos")]
pub(super) fn find_own_listeners(port: u16) -> Option<Vec<u32>> {
    let user = rustix::process::getuid().as_raw().to_string();
    let output = std::process::Command::new("/usr/sbin/lsof")
        .args(["-nP", "-a", "-u", &user, "-sTCP:LISTEN", "-t"])
        .arg(format!("-iTCP:{port}"))
        .output()
        .inspect_err(|error| log::error!("Could not ask who listens on the port: {error}"))
        .ok()?;
    let listing = String::from_utf8_lossy(&output.stdout);
    Some(
        listing
            .lines()
            .filter_map(|line| line.trim().parse().ok())
            .collect(),
    )
}

#[cfg(target_os = "linux")]
pub(super) fn find_own_listeners(port: u16) -> Option<Vec<u32>> {
    let user = rustix::process::getuid().as_raw();
    let table = std::fs::read_to_string("/proc/net/tcp")
        .inspect_err(|error| log::error!("Could not ask who listens on the port: {error}"))
        .ok()?;
    let sockets = parse_listening_sockets(&table, port, user);
    // Another user's processes don't show their files, so none of them can be found here.
    let processes = std::fs::read_dir("/proc").ok()?;
    Some(
        processes
            .flatten()
            .filter_map(|entry| entry.file_name().to_str()?.parse().ok())
            .filter(|pid| holds_one_of(*pid, &sockets))
            .collect(),
    )
}

/// Return the links by which `/proc` names the sockets of a user that listen on a port.
#[cfg(any(target_os = "linux", test))]
fn parse_listening_sockets(table: &str, port: u16, user: u32) -> Vec<String> {
    const LISTENING: &str = "0A";
    table
        .lines()
        .skip(1)
        .filter_map(|line| {
            let fields: Vec<_> = line.split_whitespace().collect();
            let (_, hex_port) = fields.get(1)?.split_once(':')?;
            let is_ours = *fields.get(3)? == LISTENING
                && u16::from_str_radix(hex_port, 16).ok()? == port
                && fields.get(7)?.parse::<u32>().ok()? == user;
            is_ours.then(|| format!("socket:[{}]", fields[9]))
        })
        .collect()
}

#[cfg(target_os = "linux")]
fn holds_one_of(pid: u32, sockets: &[String]) -> bool {
    std::fs::read_dir(format!("/proc/{pid}/fd")).is_ok_and(|files| {
        files
            .flatten()
            .filter_map(|file| std::fs::read_link(file.path()).ok())
            .any(|target| {
                sockets
                    .iter()
                    .any(|socket| target.as_os_str() == socket.as_str())
            })
    })
}

#[cfg(windows)]
pub(super) fn find_own_listeners(port: u16) -> Option<Vec<u32>> {
    // Windows doesn't tell the owner of another user's process, which then isn't listed.
    let script = format!(
        "Get-NetTCPConnection -State Listen -LocalPort {port} -ErrorAction SilentlyContinue |
         Select-Object -ExpandProperty OwningProcess -Unique | ForEach-Object {{
           $process = Get-CimInstance Win32_Process -Filter \"ProcessId=$_\"
           $owner = Invoke-CimMethod -InputObject $process -MethodName GetOwnerSid
           $user = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
           if ($owner.Sid -eq $user) {{ $_ }}
         }}"
    );
    let output = super::process::run_powershell(&script)
        .inspect_err(|error| log::error!("Could not ask who listens on the port: {error}"))
        .ok()?;
    Some(
        output
            .lines()
            .filter_map(|line| line.trim().parse().ok())
            .collect(),
    )
}

#[cfg(test)]
mod tests {
    use super::parse_listening_sockets;

    #[test]
    fn only_listening_sockets_of_the_user_on_the_port_count() {
        let table = "\
  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode
   0: 0100007F:2253 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 111 1
   1: 0100007F:2253 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1001        0 222 1
   2: 0100007F:2253 0100007F:9C40 01 00000000:00000000 00:00000000 00000000  1000        0 333 1
   3: 0100007F:1F90 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 444 1
";

        assert_eq!(parse_listening_sockets(table, 8787, 1000), ["socket:[111]"]);
    }
}
