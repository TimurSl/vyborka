{
  description = "Vyborka: a \"would you rather\" Telegram bot with a web panel";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs = {
    self,
    nixpkgs,
  }: let
    systems = ["x86_64-linux" "aarch64-linux"];
    forAll = f: nixpkgs.lib.genAttrs systems (s: f nixpkgs.legacyPackages.${s});
  in {
    packages = forAll (pkgs: rec {
      vyborka = pkgs.callPackage ./nix/package.nix {};
      default = vyborka;
    });

    nixosModules.default = import ./nix/module.nix self;
    nixosModules.vyborka = self.nixosModules.default;

    devShells = forAll (pkgs: {
      default = pkgs.mkShell {packages = [pkgs.python3];};
    });
  };
}
