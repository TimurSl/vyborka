self: {
  config,
  lib,
  pkgs,
  ...
}: let
  cfg = config.services.vyborka;
  inherit (lib) mkEnableOption mkOption mkIf types optional;

  env = {
    VYBORKA_DB = "${cfg.dataDir}/vyborka.sqlite3";
    VYBORKA_HOST = cfg.host;
    VYBORKA_PORT = toString cfg.port;
    VYBORKA_SECURE_COOKIE = cfg.secureCookie;
    VYBORKA_INTERVAL_HOURS = toString cfg.intervalHours;
    VYBORKA_POST_TO_ALL_CHATS = lib.boolToString cfg.postToAllChats;
    VYBORKA_CHAT_IDS = lib.concatMapStringsSep "," toString cfg.chatIds;
    VYBORKA_VOTE_TEMPLATE = cfg.voteTemplate;
    VYBORKA_API_URL = cfg.telegramApiUrl;
    PYTHONUNBUFFERED = "1";
  };

  credentials =
    optional (cfg.telegramTokenFile != null) "telegram-token:${cfg.telegramTokenFile}"
    ++ optional (cfg.panelPasswordFile != null) "panel-password:${cfg.panelPasswordFile}";
in {
  options.services.vyborka = {
    enable = mkEnableOption "the \"would you rather\" Telegram bot with a web panel";

    package = mkOption {
      type = types.package;
      default = self.packages.${pkgs.stdenv.hostPlatform.system}.default;
      defaultText = lib.literalExpression "vyborka.packages.\${system}.default";
    };

    host = mkOption {
      type = types.str;
      default = "127.0.0.1";
      description = "Panel listen address. Expose it through nginx (the domain option) rather than directly.";
    };

    port = mkOption {
      type = types.port;
      default = 8096;
    };

    dataDir = mkOption {
      type = types.path;
      default = "/var/lib/vyborka";
      readOnly = true;
      description = "Where the SQLite database lives (StateDirectory).";
    };

    domain = mkOption {
      type = types.nullOr types.str;
      default = null;
      example = "vybor.example.com";
      description = "If set, an nginx vhost with ACME is created in front of the panel.";
    };

    secureCookie = mkOption {
      type = types.enum ["auto" "always" "never"];
      default = "auto";
      description = ''
        Secure flag on the panel login cookie. "auto" sets it only when the panel is opened over
        https (nginx passes X-Forwarded-Proto), so logging in also works over plain http,
        e.g. through an SSH tunnel before DNS and the certificate are ready.
      '';
    };

    telegramTokenFile = mkOption {
      type = types.nullOr types.str;
      default = null;
      example = "/run/agenix/vyborka-telegram-token";
      description = ''
        File with the bot token from @BotFather (e.g. an agenix path). It never enters the store;
        the service reads it via systemd LoadCredential. Without a token only the panel runs.
      '';
    };

    telegramApiUrl = mkOption {
      type = types.str;
      default = "https://api.telegram.org";
      example = "http://127.0.0.1:8086";
      description = "Bot API URL. Point it at a self-hosted telegram-bot-api server if you have one.";
    };

    panelPasswordFile = mkOption {
      type = types.nullOr types.str;
      default = null;
      example = "/run/agenix/vyborka-panel-password";
      description = "File with the web panel password. Without it the panel is locked for everyone.";
    };

    intervalHours = mkOption {
      type = types.numbers.positive;
      default = 6;
      description = "How often (hours) the bot posts a random question to every chat with autopost on.";
    };

    postToAllChats = mkOption {
      type = types.bool;
      default = true;
      description = ''
        Turn autopost on in every group the bot is added to. If false, new chats show up
        in the panel with autopost off and you enable it by hand.
      '';
    };

    chatIds = mkOption {
      type = types.listOf (types.either types.str types.int);
      default = [];
      example = ["@my_channel" (-1001234567890)];
      description = "Chats and channels that always get posts. In a channel the bot must be an admin.";
    };

    voteTemplate = mkOption {
      type = types.str;
      default = "{name} выбрал вариант {n}: {text}";
      description = "What the bot writes after a button press (the default is Russian). Placeholders: {name}, {n}, {text}.";
    };
  };

  config = mkIf cfg.enable {
    users.users.vyborka = {
      isSystemUser = true;
      group = "vyborka";
      home = cfg.dataDir;
    };
    users.groups.vyborka = {};

    systemd.services.vyborka = {
      description = "Vyborka: would-you-rather Telegram bot and web panel";
      wantedBy = ["multi-user.target"];
      after = ["network-online.target"];
      wants = ["network-online.target"];
      environment = env;
      serviceConfig = {
        ExecStartPre = "${lib.getExe cfg.package} init";
        ExecStart = "${lib.getExe cfg.package} serve";
        Restart = "on-failure";
        RestartSec = 5;
        LoadCredential = credentials;

        User = "vyborka";
        Group = "vyborka";
        StateDirectory = "vyborka";
        StateDirectoryMode = "0750";
        WorkingDirectory = cfg.dataDir;
        UMask = "0077";
        NoNewPrivileges = true;
        PrivateTmp = true;
        PrivateDevices = true;
        ProtectSystem = "strict";
        ProtectHome = true;
        ProtectKernelTunables = true;
        ProtectKernelModules = true;
        ProtectKernelLogs = true;
        ProtectControlGroups = true;
        ProtectClock = true;
        ProtectHostname = true;
        RestrictSUIDSGID = true;
        RestrictNamespaces = true;
        RestrictRealtime = true;
        LockPersonality = true;
        MemoryDenyWriteExecute = true;
        RestrictAddressFamilies = ["AF_INET" "AF_INET6" "AF_UNIX"];
        SystemCallArchitectures = "native";
        SystemCallFilter = ["@system-service" "~@privileged"];
        CapabilityBoundingSet = "";
        ReadWritePaths = [cfg.dataDir];
      };
    };

    services.nginx = mkIf (cfg.domain != null) {
      enable = true;
      virtualHosts.${cfg.domain} = {
        forceSSL = true;
        enableACME = true;
        locations."/" = {
          proxyPass = "http://${cfg.host}:${toString cfg.port}";
          extraConfig = ''
            proxy_set_header Host $host;
            proxy_set_header X-Real-IP $remote_addr;
            proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
            proxy_set_header X-Forwarded-Proto $scheme;
            client_max_body_size 300k;
          '';
        };
      };
    };
  };
}
