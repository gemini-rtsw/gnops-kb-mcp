# gnops-kb-mcp: MCP server for the team's shared Claude notes, shipped as a
# container for the gemini-rtsw-ci pipeline. The RPM installs a systemd unit;
# the unit pulls and runs the image built from this same commit.

# $GIT_HASH is passed in by build_rpm.sh; git is only the fallback.
%define git_hash %(if [ -n "$GIT_HASH" ]; then echo "$GIT_HASH"; else git rev-parse --short HEAD 2>/dev/null || echo nogit; fi)
%global appimage ghcr.io/gemini-rtsw/gnops-kb-mcp

Name:      gnops-kb-mcp
Version:   0.2.0
Release:   4.git%{git_hash}%{?dist}
Summary:   MCP server serving the team's shared notes (briefings) to Claude sessions
License:   Proprietary
Source0:   %{name}-%{version}.tar.gz
BuildArch: noarch
BuildRequires: systemd-rpm-macros
Requires:  systemd
Requires:  curl
Requires:  util-linux

%description
Runs the gnops-kb-mcp container as a systemd service. It serves an MCP endpoint
(http://<host>:8002/mcp) that gives Claude sessions the team's briefings and
notes from a git repo, and lets sessions propose note updates as pull
requests for review. Notes live in /var/lib/gnops-kb-mcp.
After an install or upgrade run gnops-kb-mcp-setup: it loads what the version
needs, while an older one keeps answering, and then starts it.

%prep
%autosetup

%build
# Pin the setup command to the exact image built alongside this RPM.
sed -e 's|@IMAGE@|%{appimage}:%{version}-git%{git_hash}|' deploy/%{name}-setup.in > %{name}-setup
# A new server starts with the same search as a new install on a Mac.
grep -E '^KB_[A-Z_]+=' src/settings-category.env | while read -r line; do
    grep -qxF "$line" deploy/%{name}.sysconfig || { echo "ERROR: deploy/%{name}.sysconfig lacks $line" >&2; exit 1; }
done
if grep -q '@IMAGE@' %{name}-setup; then echo "ERROR: placeholder not substituted" >&2; exit 1; fi

%install
install -Dpm 0755 %{name}-setup %{buildroot}%{_sbindir}/%{name}-setup
install -Dpm 0644 install.sh %{buildroot}%{_libexecdir}/%{name}/install.sh
install -Dpm 0644 deploy/%{name}.service %{buildroot}%{_unitdir}/%{name}.service
# 0600: holds the GitHub token for the notes repo.
install -Dpm 0600 deploy/%{name}.sysconfig %{buildroot}%{_sysconfdir}/sysconfig/%{name}
install -dm 0750 %{buildroot}%{_sharedstatedir}/%{name}
install -dm 0755 %{buildroot}%{_sharedstatedir}/%{name}-setup
touch %{buildroot}%{_sharedstatedir}/%{name}-setup/image.env

%pre
# From a package whose unit named the image itself: that version stays the one to start until the setup command ran.
unit=%{_unitdir}/%{name}.service
state=%{_sharedstatedir}/%{name}-setup
if [ $1 -gt 1 ] && [ ! -e $state/image.env ] && grep -q '^Environment=IMAGE=' $unit 2>/dev/null &&
   { systemctl is-active -q %{name} || systemctl is-enabled -q %{name}; } 2>/dev/null; then
    mkdir -p $state && sed -n 's/^Environment=//p' $unit | grep '^IMAGE=' > $state/image.env
fi
exit 0

%post
%systemd_post %{name}.service
if [ $1 -gt 1 ]; then
    echo "gnops-kb-mcp: a running server stays on the version before. To load this one and switch to it: sudo gnops-kb-mcp-setup"
else
    echo "gnops-kb-mcp: to ask for the token, load everything and start the service: sudo gnops-kb-mcp-setup"
fi
%preun
%systemd_preun %{name}.service
%postun
%systemd_postun %{name}.service

%files
%{_sbindir}/%{name}-setup
%{_libexecdir}/%{name}
%{_unitdir}/%{name}.service
%config(noreplace) %{_sysconfdir}/sysconfig/%{name}
# The container runs as nobody and keeps the notes checkout here.
%dir %attr(0750,nobody,nobody) %{_sharedstatedir}/%{name}
# Root's: names the image the service starts. Written by the setup command.
%dir %{_sharedstatedir}/%{name}-setup
%ghost %{_sharedstatedir}/%{name}-setup/image.env

%changelog
* Thu Dec 31 2026 Hawi Stecher <hawi.stecher@noirlab.edu> - 0.2.0-4
- A token that GitHub refuses is recognised, and the next setup asks for a new one.

* Thu Dec 31 2026 Hawi Stecher <hawi.stecher@noirlab.edu> - 0.2.0-3
- gnops-kb-mcp-setup is the same script as install.sh, and asks for the token.
- A new server starts with the search by category, as install.sh does. The
  settings of a server that is already set up stay.

* Thu Dec 31 2026 Hawi Stecher <hawi.stecher@noirlab.edu> - 0.2.0-2
- gnops-kb-mcp-setup loads everything a version needs and then starts it; until
  then, and after a failure or a reboot, the version before stays in use.

* Thu Dec 24 2026 Hawi Stecher <hawi.stecher@noirlab.edu> - 0.2.0-1
- CORE_MODE=small: a short core, start_task and find (words, an embedding model
  and tags) instead of the whole core up front. Off by default; the full core is unchanged.
- Other sources (faults, tickets) searched beside the notes. They and the vectors
  come from the notes repo's kb-data release. They share one fixed room in an answer.
- Outdated text stays, marked, and the current text comes first. Sessions ask before
  they save a correction. Answers say so while sources are still loading.

* Thu Oct 29 2026 Hawi Stecher <hawi.stecher@noirlab.edu> - 0.1.0-1
- Initial package: briefings, notes search, distill prompts and
  pull-request proposals over MCP; /start for a SessionStart hook.
