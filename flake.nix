{
  description = "pi & omp agent analytics dashboard (FastAPI + Astro + SQLite)";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";
    flake-utils.url = "github:numtide/flake-utils";
  };

  outputs =
    { self, nixpkgs, flake-utils }:
    flake-utils.lib.eachDefaultSystem (
      system:
      let
        pkgs = import nixpkgs { inherit system; };
        lib = pkgs.lib;
        py = pkgs.python312.pkgs;

        version = "1.0.0";
        executableName = "pi-stats";

        # Only the backend, its tests and packaging metadata travel into the
        # wheel; the Astro tree (and node_modules) stay out of it.
        backendSource = lib.cleanSourceWith {
          src = ./.;
          filter =
            path: _type:
            let
              base = baseNameOf (toString path);
              inTree = prefix: lib.hasPrefix (toString prefix) (toString path);
              junk = lib.any (suffix: lib.hasSuffix suffix base) [
                ".pyc"
                ".pyo"
                ".pytest_cache"
                ".egg-info"
                ".db"
                ".db-wal"
                ".db-shm"
              ] || base == "__pycache__" || base == "node_modules" || base == "dist";
            in
            (!junk) && (inTree ./backend || inTree ./tests || base == "pyproject.toml" || base == "README.md");
        };

        frontend = pkgs.buildNpmPackage {
          pname = "pi-stats-frontend";
          inherit version;
          src = ./frontend;

          # hashes frontend/package-lock.json
          npmDepsHash = "sha256-HKDRioTCuzaxHlqA2/nDg1Ls6zMIzxWgeGeYv/luWYg=";
          npmRootHacks = [ "@tailwindcss/oxide-wasm32-wasi" ];

          ASTRO_TELEMETRY_DISABLED = 1;

          buildAndTestPhase = ''
            runHook preBuild
            npm run build
            runHook postBuild
          '';

          installPhase = ''
            runHook preInstall
            install -d "$out"
            cp -r dist/. "$out/"
            runHook postInstall
          '';

          meta = {
            description = "Static bundle of the pi-stats dashboard (Astro + ECharts)";
            homepage = "https://github.com/C10udburst/pi-dashboard";
            license = lib.licenses.mit;
          };
        };

        pythonEnv = py.python.withPackages (
          ps: [
            ps.fastapi
            ps.uvicorn
            ps.apscheduler
            ps.tiktoken
            ps.pytest
            ps.httpx
          ]
        );

        backend = py.buildPythonApplication {
          pname = "pi-stats-backend";
          inherit version executableName;
          src = backendSource;
          format = "pyproject";

          nativeBuildInputs = [ py.setuptoolsBuildHook py.wheel ];

          propagatedBuildInputs = [
            py.fastapi
            py.uvicorn
            py.apscheduler
          ];

          optional-dependencies.tokens = [ py.tiktoken ];

          nativeCheckInputs = [
            py.pytest
            py.httpx
            py.tiktoken
          ];

          # tiktoken fetches its BPE data on first use; keep the test run honest
          # about running without network (the parser has a fallback).
          preCheck = ''
            export HOME="$TMPDIR"
            export PYTHONDONTWRITEBYTECODE=1
          '';
          checkPhase = ''
            runHook preCheck
            pytest -q
            runHook postCheck
          '';

          passthru = {
            inherit frontend pythonEnv;
          };

          meta = {
            description = "Session-log ingestion and query API for pi / omp agents";
            homepage = "https://github.com/C10udburst/pi-dashboard";
            license = lib.licenses.mit;
            mainProgram = executableName;
          };
        };

        # One binary, one port: the JSON API and the compiled Astro bundle.
        pi-stats = pkgs.writeShellApplication {
          name = executableName;
          runtimeInputs = [ backend pythonEnv ];
          text = ''
            export PI_STATS_STATIC_DIR="''${PI_STATS_STATIC_DIR:-${frontend}}"
            exec ${backend}/bin/${executableName} "$@"
          '';
          meta = {
            description = "pi / omp agent analytics dashboard (API + static UI on one port)";
            mainProgram = executableName;
            license = lib.licenses.mit;
          };
        };

        # Launcher for a desktop session: compiles nothing (the bundle is
        # already built), serves API + UI, prints the URL and asks a
        # Chromium-family browser for an --app= window.
        gui = pkgs.writeShellApplication {
          name = "pi-stats-gui";
          runtimeInputs = [ backend pythonEnv ];
          text = ''
            export PI_STATS_STATIC_DIR="''${PI_STATS_STATIC_DIR:-${frontend}}"
            exec ${backend}/bin/pi-stats-gui "$@"
          '';
          meta = {
            description = "serve the pi / omp dashboard and open it in an app window";
            mainProgram = "pi-stats-gui";
            license = lib.licenses.mit;
          };
        };

        dockerImage = pkgs.dockerTools.buildLayeredImage {
          name = "ghcr.io/c10udburst/pi-stats";
          tag = version;

          contents = [
            pi-stats
            pythonEnv
            pkgs.cacert
            pkgs.iana-etc
            pkgs.tzdata
            pkgs.bashInteractive
          ];

          extraCommands = ''
            mkdir -p etc tmp var/tmp var/lib
            echo 'pi-stats:x:65534:65534:pi-stats:/:/var/empty' > etc/passwd
            echo 'nogroup:x:65534:' > etc/group
          '';

          config = {
            Entrypoint = [ "${pi-stats}/bin/${executableName}" ];
            Cmd = [
              "--host"
              "0.0.0.0"
              "--port"
              "8000"
            ];
            ExposedPorts = { "8000/tcp" = { }; };
            Env = [
              # /data is probed for .pi and .omp; /db holds the SQLite file.
              "PI_STATS_DB_PATH=/db/pi-stats.db"
              "PI_STATS_HOST=0.0.0.0"
              "PI_STATS_PORT=8000"
              "HOME=/tmp"
              "PYTHONDONTWRITEBYTECODE=1"
            ];
            Volumes = {
              "/data" = { description = "host for .pi / .omp session trees"; };
              "/db" = { description = "persistent SQLite directory"; };
            };
            User = "65534";
            Labels = {
              "org.opencontainers.image.title" = "pi-stats";
              "org.opencontainers.image.description" = "Analytics for pi and omp agent session logs";
              "org.opencontainers.image.source" = "https://github.com/C10udburst/pi-dashboard";
              "org.opencontainers.image.version" = version;
            };
          };
        };

        devShell = pkgs.mkShell {
          name = "pi-stats-dev";
          packages = [
            pythonEnv
            pkgs.nodejs_22
            pkgs.git
            pkgs.ripgrep
          ];
          shellHook = ''
            export PYTHONPATH="$PWD/backend''${PYTHONPATH:+:$PYTHONPATH}"
            export PI_STATS_DB_PATH="''${PI_STATS_DB_PATH:-$PWD/.dev/pi-stats.db}"
            echo "pi-stats dev shell"
            echo "  backend : python -m pi_stats --help        (PYTHONPATH=$PYTHONPATH)"
            echo "  frontend: cd frontend && npm install && npm run dev   (:4321 proxies /api)"
            echo "  tests   : pytest -q"
          '';
        };
      in
      {
        packages = {
          inherit frontend backend dockerImage gui;
          pi-stats = pi-stats;
          default = pi-stats;
        };

        apps.default = {
          type = "app";
          program = "${pi-stats}/bin/${executableName}";
        };

        apps.gui = {
          type = "app";
          program = "${gui}/bin/pi-stats-gui";
        };

        devShells.default = devShell;

        checks = {
          inherit frontend backend;

          pytest = pkgs.runCommand "pi-stats-pytest" { nativeBuildInputs = [ pythonEnv ]; } ''
            cp -r ${backendSource} ./src
            cd src
            export HOME="$TMPDIR" PYTHONDONTWRITEBYTECODE=1
            pytest -q
            touch "$out"
          '';

          # the launcher must stay usable headless: no browser, no display
          gui = pkgs.runCommand "pi-stats-gui" { nativeBuildInputs = [ gui ]; } ''
            pi-stats-gui --help | grep -q -- '--list-browsers'
            pi-stats-gui --help | grep -q -- '--rebuild'
            pi-stats-gui --list-browsers || true
            touch "$out"
          '';

          cli = pkgs.runCommand "pi-stats-cli" { nativeBuildInputs = [ pi-stats ]; } ''
            pi-stats --version | grep -q '${version}'
            pi-stats --help | grep -q -- '--poll-interval'
            pi-stats --help | grep -q -- '--static-dir'
            test -f '${frontend}/index.html'
            test -f '${frontend}/overview.html'
            touch "$out"
          '';
        };
      }
    )
    // {
      # Available through an overlay as well as `packages`, so a user can add it
      # to nixpkgs without importing the flake's package set directly.
      overlays.default = final: _prev: {
        pi-stats = self.packages.${final.stdenv.hostPlatform.system}.pi-stats;
        pi-stats-frontend = self.packages.${final.stdenv.hostPlatform.system}.frontend;
        pi-stats-backend = self.packages.${final.stdenv.hostPlatform.system}.backend;
      };

      nixosModules.default =
        { config, lib, pkgs, ... }:
        let
          cfg = config.services.pi-stats;
          defaultPackage = self.packages.${pkgs.stdenv.hostPlatform.system}.default;
          settings = cfg.settings;
        in
        {
          options.services.pi-stats = {
            enable = lib.mkEnableOption "pi-stats agent analytics dashboard";

            package = lib.mkOption {
              type = lib.types.package;
              default = defaultPackage;
              defaultText = lib.literalExpression "self.packages.<system>.default";
              description = "pi-stats package to run.";
            };

            roots = lib.mkOption {
              type = lib.types.listOf lib.types.str;
              default = [ ];
              example = [ "/home/alice/.pi" "/home/alice/.omp" ];
              description = "Session roots to scan; empty falls back to the service user's ~/.pi and ~/.omp.";
            };

            openFirewall = lib.mkOption {
              type = lib.types.bool;
              default = false;
              description = "Open the listening port in the firewall.";
            };

            settings = lib.mkOption {
              type = lib.types.submodule {
                options = {
                  host = lib.mkOption { type = lib.types.str; default = "127.0.0.1"; };
                  port = lib.mkOption { type = lib.types.port; default = 8000; };
                  dbPath = lib.mkOption {
                    type = lib.types.str;
                    default = "/var/lib/pi-stats/pi-stats.db";
                  };
                  pollInterval = lib.mkOption {
                    type = lib.types.int;
                    default = 60;
                    description = "Seconds between background scans; 0 disables polling.";
                  };
                  refreshPricing = lib.mkOption {
                    type = lib.types.bool;
                    default = true;
                    description = "Refresh the public price catalogues during sync.";
                  };
                };
              };
              default = { };
            };
          };

          config = lib.mkIf cfg.enable {
            systemd.services.pi-stats = {
              description = "pi / omp agent analytics dashboard";
              after = [ "network.target" ];
              wantedBy = [ "multi-user.target" ];
              serviceConfig = {
                DynamicUser = true;
                StateDirectory = "pi-stats";
                Restart = "on-failure";
                ExecStart = lib.concatStringsSep " " (
                  [
                    (lib.getExe cfg.package)
                    "--host"
                    settings.host
                    "--port"
                    (toString settings.port)
                    "--db-path"
                    settings.dbPath
                    "--poll-interval"
                    (toString settings.pollInterval)
                  ]
                  ++ lib.optionals (!settings.refreshPricing) [ "--no-pricing-refresh" ]
                  ++ lib.concatMap (root: [ "--root" (lib.escapeShellArg root) ]) cfg.roots
                );
              };
            };
            networking.firewall.allowedTCPPorts = lib.optionals cfg.openFirewall [ settings.port ];
          };
        };
    };
}
