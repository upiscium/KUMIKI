# NixOS module of KAGARI MVI (#504, ADR-0012 追補). What is owned comes from owned.json, which
# kagari_mvi_owned.py writes: the imperative `install` is made from the same list (a test keeps both equal).
# GitHub and Claude logins are not made here (README: kagari-runner's `gh`, kagari-agent's Claude).
# `gh` is put in the system (ghPackage, the same one as in the unit's PATH) for that login; `claude` is not.
self: { config, lib, pkgs, ... }:
let
  cfg = config.services.kagari-mvi;
  owned = builtins.fromJSON (builtins.readFile ./owned.json);
  kumiki = "${self}";
  python = "${pkgs.python3}/bin/python3";
  binPath = "/run/wrappers/bin:${lib.makeBinPath [ pkgs.git cfg.ghPackage pkgs.openssh pkgs.python3 pkgs.coreutils pkgs.gnugrep pkgs.gnused pkgs.bash ]}:/run/current-system/sw/bin";
  fill = text: builtins.replaceStrings
    [ "@KUMIKI@" "@PYTHON@" "@SLOTS@" "@INTERVAL@" "@API_BIND@" ]
    [ kumiki python (toString cfg.slots) (toString cfg.interval) cfg.apiBind ] text;
  # Only difference from the imperative unit: PATH, because a NixOS unit has no /usr/bin.
  withPath = text: builtins.replaceStrings [ "[Service]\n" ] [ "[Service]\nEnvironment=PATH=${binPath}\n" ] text;
  # The cycle is a oneshot the timer starts: a switch must not stop a running one (SIGTERM) nor wait for a new one.
  # X-RestartIfChanged=false (= restartIfChanged = false) only for it; the next timer start uses the new unit.
  keepRunning = text: builtins.replaceStrings [ "[Unit]\n" ] [ "[Unit]\nX-RestartIfChanged=false\n" ] text;
  unitText = name: unit: if name == "kagari-mvi.service" then keepRunning (withPath (fill unit.text)) else withPath (fill unit.text);
in {
  options.services.kagari-mvi = {
    enable = lib.mkEnableOption "KAGARI MVI worker (timer, read-only API, users and directories)";
    slots = lib.mkOption {
      type = lib.types.ints.between 1 owned.limits.slotsMax;
      default = 1;
      description = "Agents allowed at once on this host (/etc/kagari-mvi/slots).";
    };
    interval = lib.mkOption {
      type = lib.types.ints.between 1 owned.limits.intervalMax;
      default = owned.limits.intervalDefault;
      description = "Minutes between the end of one cycle and the next (OnUnitInactiveSec).";
    };
    apiBind = lib.mkOption {
      type = lib.types.str;
      default = owned.limits.apiBindDefault;
      description = "HOST:PORT of the read-only API (/etc/kagari-mvi/api).";
    };
    ghPackage = lib.mkOption {
      type = lib.types.package;
      default = pkgs.gh;
      defaultText = lib.literalExpression "pkgs.gh";
      description = "The gh put in environment.systemPackages (for `sudo -iu kagari-runner gh auth login`) and in the unit's PATH.";
    };
    agentPackages = lib.mkOption {
      type = lib.types.listOf lib.types.package;
      default = [ pkgs.python3 ];
      defaultText = lib.literalExpression "[ pkgs.python3 ]";
      description = "Put in environment.systemPackages: kagari-agent's Claude runs in a login shell (sh -lc), which does not see the unit's PATH.";
    };
    piPackage = lib.mkOption {
      type = lib.types.nullOr lib.types.package;
      default = null;
      example = lib.literalExpression "pkgs.pi-coding-agent";
      description = "Pi (#433), pinned by Nix. null: off. Else /etc/kagari-mvi/pi holds its absolute path and version, and an Issue with `### 実行役：pi` runs on it.";
    };
    targets = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ ];
      example = [ "upiscium/kagari-mvi-sandbox upiscium 1" ];
      description = "Rows of /etc/kagari-mvi/targets: `OWNER/REPO ACTOR [WORKERS] [plan=N[,N]]`.";
    };
  };

  config = lib.mkIf cfg.enable {
    users.groups = { ${owned.group} = { }; }
      // builtins.listToAttrs (map (u: { name = u.name; value = { }; }) owned.users);
    users.users = builtins.listToAttrs (map (u: {
      name = u.name;
      value = { isNormalUser = true; createHome = true; group = u.name; shell = pkgs.bashInteractive; extraGroups = u.extraGroups; };
    }) owned.users);

    # secretsDir (#437): the directory only. The files are put there by hand, never through the nix store.
    systemd.tmpfiles.rules = map (d: "d ${d.path} ${d.mode} ${d.owner} ${d.group} -") (owned.dirs ++ [ owned.secretsDir ]);
    environment.systemPackages = [ cfg.ghPackage ] ++ cfg.agentPackages;
    security.sudo.extraConfig = owned.sudoers;

    environment.etc = (lib.mapAttrs' (path: text: lib.nameValuePair path { text = fill text; }) owned.etc)
    // lib.optionalAttrs (cfg.piPackage != null) {
      "kagari-mvi/pi".text = "${cfg.piPackage}/bin/pi\n${cfg.piPackage.version}\n";
    } // {
      ${owned.targets}.text = lib.concatMapStrings (row: row + "\n") cfg.targets;
      ${owned.marker}.text = "managed by the NixOS module services.kagari-mvi; KUMIKI ${kumiki}\n";
    };

    systemd.units = lib.mapAttrs (name: unit: {
      text = unitText name unit;
      wantedBy = unit.wantedBy;
    }) owned.units;
  };
}
