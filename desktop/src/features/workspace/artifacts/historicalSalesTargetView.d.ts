import type {
  ArtifactViewContribution,
  DbfoxFrontendRuntimeSdk,
  FrontendExtensionHost,
} from "../../../../../sdk/frontend/index";

export function createComparisonReportView(
  React: DbfoxFrontendRuntimeSdk["React"],
  ResourceIcon: FrontendExtensionHost["ui"]["ResourceIcon"],
): ArtifactViewContribution<unknown>;
