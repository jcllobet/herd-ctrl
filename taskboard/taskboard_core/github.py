import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, build_opener

from .remote import NoRedirect, USER_AGENT
from .store import BoardError


def github(url, token=None, form=None):
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    data = urlencode(form).encode() if form is not None else None
    try:
        with build_opener(NoRedirect()).open(Request(url, data=data, headers=headers), timeout=15) as response:
            return json.load(response) if response.status != 204 else None
    except HTTPError as exc:
        with exc:
            if exc.code in (401, 403, 404):
                raise BoardError("forbidden", "GitHub did not grant access to this repository") from None
        raise BoardError("upstream_error", f"GitHub returned HTTP {exc.code}") from None
    except (OSError, URLError, ValueError) as exc:
        raise BoardError("upstream_error", "GitHub is unavailable") from exc


class GitHubApp:
    def __init__(self, slug, client_id, secret):
        self.slug, self.client_id, self.secret = slug, client_id, secret

    def device(self):
        device = github("https://github.com/login/device/code", form={"client_id": self.client_id})
        if not device.get("device_code"):
            raise BoardError("invalid_state", "enable Device Flow for the configured GitHub App")
        return device

    def authorize_url(self, redirect_uri, state):
        query = urlencode({"client_id": self.client_id, "redirect_uri": redirect_uri, "state": state})
        return "https://github.com/login/oauth/authorize?" + query

    def repositories(self, token):
        """Return the user and every repository they may use through this App, as {id, name, pushed}.

        pushed is GitHub's ISO 8601 UTC time of the latest push to any branch, or None for an
        empty repository.

        This applies membership()'s rule to all installations at once: the App is installed
        on the repository, and the user can read it as a private repository or collaborates
        on it as a public one.
        """
        user = github("https://api.github.com/user", token)
        found, public = {}, {}
        for installation in self.pages("/user/installations", "installations", token):
            if installation["app_slug"] != self.slug or installation.get("suspended_at"):
                continue
            path = f"/user/installations/{installation['id']}/repositories"
            for repository in self.pages(path, "repositories", token):
                if repository["owner"]["id"] != installation["account"]["id"]:
                    continue
                (found if repository["private"] else public)[repository["id"]] = (repository["full_name"], repository.get("pushed_at"))
        if public:
            mine = {r["id"] for r in self.pages("/user/repos", None, token)}
            found.update({rid: name for rid, name in public.items() if rid in mine})
        return user, [{"id": rid, "name": name, "pushed": pushed}
                      for rid, (name, pushed) in sorted(found.items(), key=lambda item: item[1][0].lower())]

    def exchange(self, **fields):
        result = github("https://github.com/login/oauth/access_token", form={
            "client_id": self.client_id, "client_secret": self.secret, **fields})
        if "access_token" not in result:
            reason = result.get("error", "")
            if reason in ("authorization_pending", "slow_down"):
                raise BoardError(reason, "waiting for GitHub device authorization")
            raise BoardError("unauthorized", "GitHub authorization expired or was declined")
        return result

    def pages(self, path, field, token):
        for page in range(1, 10001):
            response = github(f"https://api.github.com{path}?per_page=100&page={page}", token)
            batch = response[field] if field else response
            yield from batch
            if len(batch) < 100:
                return
        raise BoardError("upstream_error", "GitHub pagination limit exceeded")

    def membership(self, token, repo):
        """Resolve the user, installed repository and collaborator permission using an App user token."""
        user = github("https://api.github.com/user", token)
        repository = github("https://api.github.com/repos/" + repo, token)
        installation = next((i for i in self.pages("/user/installations", "installations", token)
                             if i["app_slug"] == self.slug and not i.get("suspended_at")
                             and i["account"]["id"] == repository["owner"]["id"]), None)
        if installation:
            path = f"/user/installations/{installation['id']}/repositories"
            if any(r["id"] == repository["id"] for r in self.pages(path, "repositories", token)):
                if repository["private"] or any(r["id"] == repository["id"]
                                                for r in self.pages("/user/repos", None, token)):
                    return user, repository["id"]
        raise BoardError("forbidden", "this repository is outside the accessible GitHub App installation")
