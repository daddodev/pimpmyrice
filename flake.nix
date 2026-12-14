{
  description = "PimpMyRice: The overkill theme manager";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    pyproject-nix = {
      url = "github:pyproject-nix/pyproject.nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs =
    {
      self,
      nixpkgs,
      pyproject-nix,
    }:
    let
      inherit (nixpkgs) lib;
      # nixpkgs 26.11 dropped x86_64-darwin
      systems = [
        "x86_64-linux"
        "aarch64-linux"
        "aarch64-darwin"
      ];
      forAllSystems = f: lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});
      project = pyproject-nix.lib.project.loadPyproject {
        projectRoot = ./.;
      };
    in
    {
      packages = forAllSystems (
        pkgs:
        let
          python = pkgs.python3.override {
            self = python;
            packageOverrides = pyfinal: pyprev: {
              # not in nixpkgs; its wheel is pure Python
              traykit = pyfinal.buildPythonPackage rec {
                pname = "traykit";
                version = "0.1.0";
                format = "wheel";
                src = pkgs.fetchPypi {
                  inherit pname version format;
                  dist = "py3";
                  python = "py3";
                  hash = "sha256-F0D5gQsjLnrjG870D83n+Q/J7aygZMcSyZg13xfZYnM=";
                };
                dependencies = [
                  pyfinal.pillow
                ]
                ++ lib.optionals pkgs.stdenv.hostPlatform.isLinux [ pyfinal.dbus-fast ]
                ++ lib.optionals pkgs.stdenv.hostPlatform.isDarwin [ pyfinal.pyobjc-framework-Cocoa ];
                pythonImportsCheck = [ "traykit" ];
              };
            };
          };
          attrs = project.renderers.buildPythonPackage {
            inherit python;
            extras = [ "daemon" ];
          };
          pimpmyrice = python.pkgs.buildPythonApplication (
            attrs
            // {
              nativeBuildInputs = [ pkgs.installShellFiles ];
              # `pimp module install` runs git; a git the user has on PATH comes first
              makeWrapperArgs = [
                "--suffix"
                "PATH"
                ":"
                (lib.makeBinPath [ pkgs.git ])
              ];
              # cyclopts names the zsh function, and so its file, _cyclopts_pimp
              postInstall = ''
                export PYTHONPATH="$out/${python.sitePackages}:$PYTHONPATH"
                for shell in bash zsh fish; do
                  ${python.interpreter} -m pimpmyrice completions print "$shell" > "pimp.$shell"
                done
                installShellCompletion --cmd pimp --bash pimp.bash --fish pimp.fish
                installShellCompletion --zsh --name _cyclopts_pimp pimp.zsh
              ''
              # NixOS reads lib/systemd/user of the packages in systemd.packages.
              # systemd does not search the user's PATH, so ExecStart names the
              # store path.
              + lib.optionalString pkgs.stdenv.hostPlatform.isLinux ''
                install -Dm0644 -t $out/lib/systemd/user packaging/systemd/pimpmyrice.service
                substituteInPlace $out/lib/systemd/user/pimpmyrice.service \
                  --replace-fail /usr/bin/pimp $out/bin/pimp
              '';
            }
          );
        in
        {
          inherit pimpmyrice;
          default = pimpmyrice;
        }
      );

      checks = forAllSystems (pkgs: {
        inherit (self.packages.${pkgs.stdenv.hostPlatform.system}) pimpmyrice;
      });

      formatter = forAllSystems (pkgs: pkgs.nixfmt);

      devShells = forAllSystems (pkgs: {
        default = pkgs.mkShell {
          packages = with pkgs; [
            python3
            uv
          ];

          shellHook = ''
            if [ ! -f pyproject.toml ]; then
              echo "Please run this from the project root directory."
              exit 1
            fi

            # uv prefers a Python it manages, so the venv's Python can be another
            # version than python3 here; keep nixpkgs' site-packages off its path
            unset PYTHONPATH
            uv sync --dev --extra daemon
            source .venv/bin/activate
          '';
        };
      });
    };
}
