{
  description = "PimpMyRice: The overkill theme manager";

  inputs.pyproject-nix.url = "github:pyproject-nix/pyproject.nix";
  inputs.pyproject-nix.inputs.nixpkgs.follows = "nixpkgs";

  outputs =
    {
      nixpkgs,
      self,
      pyproject-nix,
      ...
    }:
    let
      project = pyproject-nix.lib.project.loadPyproject {
        projectRoot = ./.;
      };
      # TODO other archs
      pkgs = nixpkgs.legacyPackages.x86_64-linux;
      # nixpkgs has older cyclopts and textual-image than pimp needs
      python = pkgs.python3.override {
        self = python;
        packageOverrides = pyFinal: _pyPrev: {
          cyclopts = pyFinal.buildPythonPackage rec {
            pname = "cyclopts";
            version = "5.5.3";
            format = "wheel";
            src = pyFinal.fetchPypi {
              inherit pname version format;
              dist = "py3";
              python = "py3";
              hash = "sha256-YcVxPDT+FhQwuubO0t4O0ptg0Ik6wNnDSQp3qoiZBo0=";
            };
            dependencies = with pyFinal; [
              attrs
              docstring-parser
              rich
              rich-rst
            ];
          };
          textual-image = pyFinal.buildPythonPackage rec {
            pname = "textual_image";
            version = "0.14.4";
            format = "wheel";
            src = pyFinal.fetchPypi {
              inherit pname version format;
              dist = "py3";
              python = "py3";
              hash = "sha256-1eHF9VpnwrgABC2nOoMD6xl39Z5vdSatxlAhOVuHnXg=";
            };
            dependencies = with pyFinal; [
              pillow
              rich
            ];
          };
        };
      };
    in
    {
      devShells.x86_64-linux.default = pkgs.mkShell {
        buildInputs = with pkgs; [
          # Core Python
          python3
          # UV for package management
          uv
          # Development tools (still available for system use)
          ruff
          mypy
          isort
          python3Packages.python-lsp-server
          python3Packages.python-lsp-ruff
          python3Packages.pylsp-mypy
          python3Packages.pyls-isort
        ];

        shellHook = ''
          if [ ! -d ".git" ]; then
            echo "Please run this from the project root directory."
            exit 1
          fi

          if [ ! -d ".venv" ]; then
            echo "Creating virtual environment and installing dependencies with uv..."
            uv venv
            uv sync --dev --extra daemon

            echo "Installing in editable mode..."
            uv pip install -e .
          else
            echo "Virtual environment already set up. Syncing dependencies with uv..."
            uv sync --dev --extra daemon
          fi

          # Source the virtual environment
          source .venv/bin/activate
        '';
      };

      packages.x86_64-linux.pimpmyrice =
        let
          attrs = project.renderers.buildPythonPackage {
            inherit python;
            extras = [ "daemon" ];
          };
        in
        python.pkgs.buildPythonPackage (
          attrs
          // {
            nativeBuildInputs = [ pkgs.installShellFiles ];
            # cyclopts names the zsh function, and so its file, _cyclopts_pimp
            postInstall = ''
              export PYTHONPATH="$out/${python.sitePackages}:$PYTHONPATH"
              for shell in bash zsh fish; do
                ${python.interpreter} -m pimpmyrice completions print "$shell" > "pimp.$shell"
              done
              installShellCompletion --cmd pimp --bash pimp.bash --fish pimp.fish
              installShellCompletion --zsh --name _cyclopts_pimp pimp.zsh
            '';
          }
        );

      packages.x86_64-linux.default = self.packages.x86_64-linux.pimpmyrice;
    };
}
