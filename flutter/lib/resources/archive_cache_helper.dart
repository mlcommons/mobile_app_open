import 'dart:io';

import 'package:archive/archive_io.dart';

import 'package:mlperfbench/resources/file_cache_helper.dart';

class ArchiveCacheHelper {
  static const extension = '.zip';
  final FileCacheHelper fileCacheHelper;

  ArchiveCacheHelper(this.fileCacheHelper);

  String _getArchiveFolder(String cachedPath) {
    return cachedPath.substring(0, cachedPath.length - extension.length);
  }

  // If archive is cached, returns path to it
  // If archive is not cached and downloadMissing=true,
  //    downloads it and returns path to folder
  // If archive is not cached and downloadMissing=false,
  //    returns empty string
  Future<String> get(String url, bool downloadMissing) async {
    var cachePath = _getArchiveFolder(fileCacheHelper.getCachePath(url));
    if (await Directory(cachePath).exists()) {
      return cachePath;
    }
    if (!downloadMissing) {
      return '';
    }
    var file = await fileCacheHelper.get(url, true);
    await _unzipFile(file);
    return cachePath;
  }

  Future<Directory> _unzipFile(String archivePath) async {
    print('unpacking $archivePath');
    final result = Directory(_getArchiveFolder(archivePath));
    // Extract into a temp folder and move it into place only on success, so
    // an interrupted unzip never leaves a partial folder that get() accepts.
    final temp = Directory('${result.path}.tmp');
    if (await temp.exists()) {
      await temp.delete(recursive: true);
    }
    await temp.create(recursive: true);

    try {
      // Only the zip directory is read here; entry data is not decompressed.
      final input = InputFileStream(archivePath);
      final bool hasRootFolder;
      try {
        hasRootFolder = !ZipDecoder().decodeStream(input).first.isFile;
      } finally {
        await input.close();
      }

      await _extractToDisk(archivePath, temp.path);

      if (hasRootFolder) {
        // Same layout as before: a top-level folder is placed in the parent.
        await for (final entry in temp.list()) {
          final name = entry.uri.pathSegments.lastWhere((s) => s.isNotEmpty);
          final target = Directory('${result.parent.path}/$name');
          if (await target.exists()) {
            await target.delete(recursive: true);
          }
          await entry.rename(target.path);
        }
        await temp.delete(recursive: true);
      } else {
        await temp.rename(result.path);
      }
      return result;
    } catch (e) {
      if (await temp.exists()) {
        await temp.delete(recursive: true);
      }
      throw 'Could not unzip file $archivePath: $e';
    }
  }

  // The archive package buffers large entries in memory while inflating, which
  // runs out of memory on multi-GB model archives (e.g. LLM weights), so use the
  // system unzip, which streams to disk, and fall back to the archive package
  // where it is missing.
  Future<void> _extractToDisk(String archivePath, String outPath) async {
    ProcessResult? run;
    try {
      run = await Process.run('unzip', [
        '-o',
        '-q',
        '-d',
        outPath,
        archivePath,
      ]);
    } catch (_) {
      run = null;
    }
    if (run == null) {
      await _extractWithArchivePackage(archivePath, outPath);
    } else if (run.exitCode != 0) {
      throw 'unzip exited with ${run.exitCode}: ${run.stderr}';
    }
  }

  Future<void> _extractWithArchivePackage(
    String archivePath,
    String outPath,
  ) async {
    final input = InputFileStream(archivePath);
    try {
      for (final archiveFile in ZipDecoder().decodeStream(input).files) {
        final itemPath = '$outPath/${archiveFile.name}';
        if (archiveFile.isFile) {
          await File(itemPath).create(recursive: true);
          final output = OutputFileStream(itemPath);
          archiveFile.writeContent(output);
          await output.close();
        } else {
          await Directory(itemPath).create(recursive: true);
        }
      }
    } finally {
      await input.close();
    }
  }
}
