// Typed client for the RoadFix SA services.
//
// `src/generated` is produced from the services' OpenAPI documents by scripts/generate.mjs; CI
// regenerates it with scripts/check-api-client.sh and fails on uncommitted drift.
export * from './generated/index.js';
export * from './schemas.js';
export {
  ApiError,
  ResponseValidationError,
  createServiceClient,
  fetchPrincipal,
  validated,
  type CommonClient,
  type ServiceClientOptions,
} from './client.js';
