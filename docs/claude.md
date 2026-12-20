# Use mediaman from Claude

Add mediaman to Claude as a custom connector, then ask in the chat: "request the new Dune film", "what's playing on the Living Room TV", "what can I free up?".

## Before you start

- mediaman must be open on the internet at an https address on the standard port, such as `https://mediaman.example.com`. Claude connects from Anthropic's servers, not from your phone, so a home-network address does not work.
- In Settings → General & Schedule, fill in **Base URL** with that address. Without an https Base URL, `/mcp` and the sign-in endpoints answer 404.
- A reverse proxy must pass `/mcp`, `/oauth/*` and `/.well-known/oauth-*` to mediaman, with the `Authorization` and `Host` headers unchanged. A `Host` that differs from the Base URL is refused.

## Connect

On the web, [claude.ai](https://claude.ai):

1. Open the connectors page (Customize → Connectors) and choose Add custom connector.
2. Paste `https://mediaman.example.com/mcp`.
3. Sign in to mediaman when asked.
4. Press **Allow** on the page that asks "Allow Claude to use your library?".

The Claude app on iOS takes the same steps. Anthropic's help page does not say whether a connector added on the web shows up in the iOS app, so add it where you want to use it.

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
| Filter the library, keep for 7, 30 or 90 days, keep forever, delete, get a fresh copy | | yes |

Settings, users and library scans are not offered to anyone.

Delete, cancel and keep forever are two steps: Claude shows what would change and waits for your yes in the chat. After 3 deletes in a day Claude gives you a link to enter your password again.

## Disconnect

Profile → Connected apps → **Revoke**. It stops at the next call. Changing your password or signing out everywhere ends every connection too.
