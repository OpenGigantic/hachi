# Git provider integrations

Hachi supports native GitHub and GitLab integrations for repository browsing, code search, pull-request and merge-request context, issue workflows, and approval-gated GitHub write actions.

## GitHub

### Use the gh CLI

If you already use the GitHub CLI, Hachi can use that login.
Run `gh auth login` on the machine that runs Hachi, then reload Integrations.
Hachi runs `gh auth token --hostname github.com` on each request and uses that token first.
The `gh` token usually has the `repo`, `read:org`, `gist`, and `workflow` scopes, so private repositories and the approval-gated write tools work without an OAuth app.

### Create an OAuth app (fallback)

Use this when the machine does not have `gh` logged in.

1. Open GitHub Settings, Developer settings, OAuth Apps, and choose New OAuth App.
2. Set the application homepage to your Hachi URL.
3. Set the authorization callback URL to `http://localhost:8787/integrations/oauth/callback` for a local gateway, or `<HACHI_OAUTH_REDIRECT_BASE>/integrations/oauth/callback` for a hosted gateway.
4. Put the OAuth app client ID and client secret in your Hachi process environment (legacy `GITHUB_CLIENT_ID` and `GITHUB_CLIENT_SECRET` aliases also work):

   ```bash
   HACHI_OAUTH_GITHUB_CLIENT_ID=your-client-id
   HACHI_OAUTH_GITHUB_CLIENT_SECRET=your-client-secret
   ```

5. Restart Hachi, open Integrations, and select Connect on GitHub.

By default, the OAuth app requests no extra scopes and accesses public repository data only.

### Private repositories and write actions

GitHub OAuth apps do not provide a read-only scope for private source code (`repo` includes write permissions).
Hachi keeps the default OAuth scope list empty and offers three opt-in ways to grant private repository and write access:

- gh CLI login (recommended for local use): run `gh auth login` on the machine that runs Hachi.
- Fine-grained personal access token (least privilege): create a token scoped to selected repositories and permissions on GitHub, then store it in Hachi's secret vault with `hachi secrets --set github_personal_token` (or set `GITHUB_TOKEN` / `GH_TOKEN` in the process environment) and enable the `github` capability.
- Explicit OAuth scope opt-in: set `HACHI_OAUTH_GITHUB_SCOPES` (for example `HACHI_OAUTH_GITHUB_SCOPES=repo`) before starting the GitHub OAuth flow.

Hachi resolves GitHub credentials on every request in this order: `gh auth token`, OAuth token, vault `github_personal_token`, `GITHUB_TOKEN`, then `GH_TOKEN`.
Disconnecting, reconnecting, or rotating tokens takes effect without restarting Hachi.

## GitLab

### Create an OAuth application

1. Open GitLab Preferences and then Applications (or your group's application settings).
2. Create an OAuth application with callback URL `http://localhost:8787/integrations/oauth/callback` for a local gateway, or `<HACHI_OAUTH_REDIRECT_BASE>/integrations/oauth/callback` when hosted.
3. Enable the `read_user`, `read_api`, and `offline_access` scopes.
4. Put the application ID and secret in your Hachi process environment (legacy `GITLAB_CLIENT_ID` and `GITLAB_CLIENT_SECRET` aliases also work):

   ```bash
   HACHI_OAUTH_GITLAB_CLIENT_ID=your-application-id
   HACHI_OAUTH_GITLAB_CLIENT_SECRET=your-application-secret
   ```

5. Restart Hachi, open Integrations, and select Connect on GitLab.

Hachi uses the read-only `read_api` scope and `offline_access` for refresh tokens.
Expiring GitLab access tokens are refreshed automatically by the provider client.

## Available agent tools

### GitHub read tools

- `github_list_repositories`: list repositories for the connected account (`visibility`: `public`, `private`, or `all`).
- `github_get_repository`: inspect repository metadata.
- `github_list_branches`: list repository branches.
- `github_list_directory`: list files and directories at a repository path.
- `github_read_file`: read a UTF-8 text file (200 KB maximum).
- `github_list_commits`: list recent commits, optionally filtered by ref or file path.
- `github_search_code`: search code on GitHub, optionally scoped to one repository.
- `github_list_pull_requests`: list pull requests.
- `github_get_pull_request`: read pull-request metadata, mergeability, and description.
- `github_list_pull_request_files`: list changed files and truncated patch diffs for a pull request.
- `github_list_pull_request_comments`: list conversation comments on a pull request.
- `github_list_issues`: list issues in a repository (excluding pull requests).
- `github_get_issue`: read issue metadata, labels, assignees, and body.
- `github_list_issue_comments`: list comments on an issue.

### GitHub write tools (approval-gated)

Every write tool requests explicit approval through Hachi's session `ActionApprover` before sending a mutating request to GitHub.
If no approver is connected, write actions fail closed and do not contact GitHub.

- `github_create_branch`: create a new branch from a source ref or the default branch.
- `github_create_or_update_file`: create or update a UTF-8 text file on a branch with a commit message.
- `github_create_pull_request`: open a new pull request (supports draft mode).
- `github_comment_on_pull_request`: post a comment on a pull request.
- `github_merge_pull_request`: merge a pull request (`merge`, `squash`, or `rebase`).
- `github_create_issue`: create a new issue with optional body and labels.
- `github_comment_on_issue`: post a comment on an issue.
- `github_update_issue`: update an issue's state (`open` or `closed`), title, body, or labels.

### GitLab read tools

- `gitlab_list_projects`: list projects where the connected account is a member.
- `gitlab_get_project`: inspect project metadata by ID or full path.
- `gitlab_list_branches`: list project branches.
- `gitlab_read_file`: read a UTF-8 text file (200 KB maximum).
- `gitlab_list_merge_requests`: list merge requests.
- `gitlab_get_merge_request`: read merge-request metadata and description.

The GitLab client accepts numeric project IDs or full namespace paths such as `group/subgroup/project`.
Repository content paths are URL-encoded safely.

## Permissions and safety

Provider tokens are stored in Hachi's encrypted credential store.
The web UI displays connection state and lets you connect or disconnect through the Integrations screen.

GitLab tools are read-only.
GitHub write tools are gated behind Hachi's approval policy and require both user approval and a token granted write permissions.

## Disconnect

Use Integrations, select GitHub or GitLab, and choose Disconnect.
Hachi revokes GitLab tokens when possible and deletes locally stored OAuth tokens for both providers.
Revoke Hachi's authorization in your provider's Authorized applications settings to also remove any provider-side grant.
