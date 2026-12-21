import 'package:json_annotation/json_annotation.dart';

part 'env_macos.g.dart';

@JsonSerializable(fieldRename: FieldRename.snake)
class EnvMacos {
  final String osVersion;
  final String cpuFullName;

  EnvMacos({required this.osVersion, required this.cpuFullName});

  factory EnvMacos.fromJson(Map<String, dynamic> json) =>
      _$EnvMacosFromJson(json);

  Map<String, dynamic> toJson() => _$EnvMacosToJson(this);
}
