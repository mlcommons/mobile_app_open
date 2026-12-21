import 'dart:ffi';
import 'dart:io';

/// Directory of the running executable.
///
/// macOS builds are plain dylibs next to the binary, not frameworks: a
/// framework-style directory belongs to the iOS bundle layout.
String _executableDir() {
  final exe = Platform.resolvedExecutable;
  final separator = exe.lastIndexOf('/');
  return separator > 0 ? exe.substring(0, separator) : '.';
}

DynamicLibrary _getBridgeLibraryHandle() {
  if (Platform.isWindows) {
    return DynamicLibrary.open('./libs/backend_bridge.dll');
  } else if (Platform.isIOS) {
    // return DynamicLibrary.process();
    return DynamicLibrary.open('backend_bridge_fw.framework/backend_bridge_fw');
  } else if (Platform.isMacOS) {
    return DynamicLibrary.open('${_executableDir()}/libbackendbridge.dylib');
  } else if (Platform.isAndroid) {
    return DynamicLibrary.open('libbackendbridge.so');
  } else {
    throw 'unsupported platform';
  }
}

final DynamicLibrary _bridge = _getBridgeLibraryHandle();

DynamicLibrary getBridgeHandle() {
  return _bridge;
}

String libPathFromName(String libName) {
  if (Platform.isAndroid) {
    return '$libName.so';
  } else if (Platform.isIOS) {
    return '$libName.framework/$libName';
  } else if (Platform.isWindows) {
    return './libs/$libName.dll';
  } else if (Platform.isMacOS) {
    return '${_executableDir()}/$libName.dylib';
  } else {
    throw 'unsupported platform';
  }
}
