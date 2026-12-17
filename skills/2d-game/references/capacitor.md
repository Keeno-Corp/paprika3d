# Build for iOS and Android with Capacitor

Use the same React/Phaser bundle, not a Swift or Kotlin gameplay rewrite. Use a currently supported Capacitor major; keep its core, CLI and platform packages on that same major. For example, with Capacitor 8 use Node 22+ and install the Android Studio/SDK or Xcode versions required by that Capacitor release:

```sh
npm install @capacitor/core@8 @capacitor/android@8 @capacitor/ios@8
npm install --save-dev @capacitor/cli@8
npx cap init "My Game" com.example.mygame --web-dir dist
npm run build
npx cap add android
# macOS with Xcode and the iOS SDK:
npx cap add ios
npx cap sync
```

Use your intended permanent bundle/application ID instead of `com.example.mygame`. Build and run `npx cap sync` after changes to web assets or native dependencies. Keep `webDir: 'dist'` and bundle production assets locally; don't ship a live-reload `server.url`. Use relative asset references or public files as appropriate; test cold startup offline. Commit the generated native projects, but not signing files or credentials.

For an installed debug smoke test, boot an emulator or simulator first. On Android, Capacitor 8's generated project compiles with Java 21 and SDK 36: for a terminal build set `JAVA_HOME` to a JDK 21 install and `ANDROID_HOME` to the SDK. Run `npm run build`, `npx cap sync android`, and `(cd android && ./gradlew assembleDebug)`. Use `adb devices` to find the emulator serial, then `adb -s <serial> install -r android/app/build/outputs/apk/debug/app-debug.apk` and launch the app from its launcher icon. On a Mac with the iOS simulator runtime installed, use `npx cap run ios --list` to find a simulator and `npx cap run ios --target <id>` to build and install it. Launch the bundled build without live reload, tap a game control, and check that the screen actually changes. An installed debug smoke test is not a signed release build or a physical-device test.

Generate launch icons and splash assets with [Capacitor Assets](https://github.com/ionic-team/capacitor-assets) or the platform tools. Set display names, orientations and versions/build numbers deliberately. Open Android Studio with `npx cap open android` and Xcode with `npx cap open ios`. Test touch, safe areas, sound, background/resume and offline startup on a device before distributing.

- **Play Store:** produce a signed release Android App Bundle, meet current target API requirements, and verify on an internal testing track. Fill in Data Safety, rating and screenshots.
- **App Store:** on macOS, archive with Xcode and upload a signed build to App Store Connect. Test in TestFlight and complete App Privacy, privacy manifests where applicable, rating and screenshots.

Check current store requirements for your app and obtain approval before uploading, submitting, or releasing a build.
