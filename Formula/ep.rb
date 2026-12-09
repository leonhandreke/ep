# Homebrew formula for the EP macOS app. This repository is its own tap:
#   brew tap leonhandreke/ep https://github.com/leonhandreke/ep
#   brew install --HEAD leonhandreke/ep/ep
# It builds EP.app from source with xcodebuild (needs Xcode 26), ad-hoc signed. A build
# on the user's Mac is not quarantined, so Gatekeeper lets it run without a Developer ID.
class Ep < Formula
  desc "Music library manager with Obsidian-style notes and links (macOS app)"
  homepage "https://github.com/leonhandreke/ep"
  head "https://github.com/leonhandreke/ep.git", branch: "main"

  depends_on xcode: ["26.0", :build]
  depends_on macos: :sequoia

  # The app embeds prebuilt frameworks (ogg, opus, vorbis) with @rpath install names and
  # no header padding: Homebrew's relinking to absolute paths cannot rewrite them (and
  # would break the bundle's signature). The bundle finds them through its own rpath.
  preserve_rpath

  def install
    derived_data = buildpath/"DerivedData"
    xcodebuild "-project", "app/EP.xcodeproj",
               "-scheme", "EP",
               "-configuration", "Release",
               "-destination", "platform=macOS,arch=#{Hardware::CPU.arch}",
               "-derivedDataPath", derived_data,
               # SwiftPM (package manifests) and the compiler (macro plugins) run tools
               # in sandboxes of their own, which cannot nest in Homebrew's build sandbox.
               "-IDEPackageSupportDisableManifestSandbox=YES",
               "-IDEPackageSupportDisablePluginExecutionSandbox=YES",
               "-onlyUsePackageVersionsFromResolvedFile",
               "OTHER_SWIFT_FLAGS=$(inherited) -Xfrontend -disable-sandbox",
               "CODE_SIGN_IDENTITY=-",
               "DEVELOPMENT_TEAM=",
               "build"
    prefix.install derived_data/"Build/Products/Release/EP.app"
  end

  def caveats
    <<~EOS
      EP.app is installed to:
        #{opt_prefix}/EP.app
      To have it in /Applications (the link follows upgrades):
        ln -sfn #{opt_prefix}/EP.app /Applications/EP.app
    EOS
  end

  test do
    assert_path_exists prefix/"EP.app/Contents/MacOS/EP"
    system "codesign", "--verify", prefix/"EP.app"
  end
end
