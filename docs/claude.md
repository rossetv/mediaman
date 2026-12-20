# Use mediaman from Claude

Add mediaman to Claude as a custom connector, then ask in the chat: "request the new Dune film", "what's playing on the Living Room TV", "what can I free up?".

## Before you start

- mediaman must be open on the internet at an https address, such as `https://mediaman.example.com`; any port works. Claude connects from Anthropic's servers, not from your phone, so a home-network address does not work.
- In Settings → General & Schedule, fill in **Base URL** with that address. It must be a bare https address: no path, query or user part. Without one, `/mcp` and the sign-in endpoints answer 404.
- A reverse proxy must pass `/mcp`, `/oauth/*` and `/.well-known/oauth-*` to mediaman, with the `Authorization` and `Host` headers unchanged. `/mcp` answers 421 to a `Host` that differs from the Base URL. Pass the client's address on too (`X-Forwarded-For`, and `MEDIAMAN_TRUSTED_PROXIES` set), so per-address limits see real addresses: see [Https and a reverse proxy](install.md#https-and-a-reverse-proxy).

## Connect

On the web, at [claude.ai](https://claude.ai):

1. Open Settings → Connectors and choose Add custom connector.
2. Paste `https://mediaman.example.com/mcp`.
3. Sign in to mediaman when asked.
4. Press **Allow** on the page that asks "Allow Claude to use your library?".

The Claude iOS app has no steps of its own here: connectors you add on claude.ai may show up there, if Anthropic supports it for your plan. Check Anthropic's guide.

Claude's menus move between releases; [Anthropic's guide](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp) has the current ones.

## What Claude can do

Claude acts as you, with your role, and never more than the web pages allow.

| | Viewer | Admin |
|---|---|---|
| Search, what's new and popular, your taste, ratings and recommendations | yes | yes |
| Request a movie or show, see the download queue | yes | yes |
| Browse the library, see a title's details | yes | yes |
| Your own watch history | yes | yes |
| Play, pause, resume, stop, next on your paired TVs | yes | yes |
| Everyone's history | | yes |
| Cancel or retry a download | | yes |
| Filter the library, keep for 7, 30 or 90 days, keep forever, delete | | yes |
| Get a fresh copy of a removed title | a film taken out to make room | anything removed |

Settings, users and library scans are not offered to anyone.

Delete, cancel and keep forever are two steps: Claude shows what would change and waits for your yes in the chat. After 3 titles deleted in a day Claude gives you a link to enter your password again.

## Disconnect

Profile → Connected apps → **Revoke**. mediaman may ask for your password first, if it is due to check it is you. It stops at the next call; Claude has to ask you to sign in again. Changing your password or signing out everywhere ends every connection too.
