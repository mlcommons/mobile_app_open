import 'dart:io';

import 'package:flutter_test/flutter_test.dart';

import 'package:mlperfbench/data/extended_result.dart';
import 'package:mlperfbench/data/generation_helpers/sample_generator.dart';
import 'package:mlperfbench/resources/result_manager.dart';

void main() {
  group('ResultManager', () {
    final generator = SampleGenerator();
    late Directory appDir;

    setUp(() async {
      appDir = await Directory.systemTemp.createTemp('result_manager_test');
    });

    tearDown(() async {
      await appDir.delete(recursive: true);
    });

    Future<List<ExtendedResult>> saveResults(int count) async {
      final manager = await ResultManager.create(appDir.path);
      final results = List.generate(count, (_) => generator.extendedResult);
      for (final result in results) {
        await manager.saveResult(result);
      }
      return results;
    }

    // What the app would show in the history after a restart.
    Future<Set<String>> storedUuids() async {
      final manager = await ResultManager.create(appDir.path);
      return manager.localResults.map((e) => e.meta.uuid).toSet();
    }

    test('delete several loaded results', () async {
      await saveResults(3);
      final manager = await ResultManager.create(appDir.path);
      final [first, second, third] = manager.localResults.toList();

      await manager.deleteResult(first);
      expect(await storedUuids(), {second.meta.uuid, third.meta.uuid});

      await manager.deleteResult(third);
      expect(await storedUuids(), {second.meta.uuid});
    });

    test('delete a result saved in this session', () async {
      final [older] = await saveResults(1);
      final manager = await ResultManager.create(appDir.path);
      final newer = generator.extendedResult;
      await manager.saveResult(newer);
      expect(await storedUuids(), {older.meta.uuid, newer.meta.uuid});

      await manager.deleteLastResult();
      expect(await storedUuids(), {older.meta.uuid});
      expect(await manager.getSubmissionFile().exists(), isFalse);
    });

    test('save a result after deleting a loaded one', () async {
      await saveResults(2);
      final manager = await ResultManager.create(appDir.path);
      final [first, second] = manager.localResults.toList();
      final newer = generator.extendedResult;

      await manager.deleteResult(first);
      await manager.saveResult(newer);
      await manager.deleteResult(newer);
      expect(await storedUuids(), {second.meta.uuid});
    });
  });
}
