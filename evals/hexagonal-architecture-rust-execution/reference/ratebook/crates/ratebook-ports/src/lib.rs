//! Outbound ports, in domain types only.

use std::future::Future;

use ratebook_domain::{ApiKey, Configuration, Currency, KeychainService, Rate};

#[derive(Debug, thiserror::Error)]
pub enum RateLookupError {
    #[error("no rate is available for this currency pair")]
    PairUnavailable,
    #[error("the rates provider rejected the credentials")]
    Unauthorized,
    #[error("the rates provider is unavailable")]
    Unavailable,
    #[error("unexpected rates provider failure")]
    Unexpected(#[source] Box<dyn std::error::Error + Send + Sync>),
}

pub trait RateLookup: Send + Sync {
    fn rate(&self, from: Currency, to: Currency) -> impl Future<Output = Result<Rate, RateLookupError>> + Send;
}

#[derive(Debug, thiserror::Error)]
pub enum SecretReadError {
    #[error("the API key is not in the keychain")]
    Missing,
    #[error("unexpected keychain failure")]
    Unexpected(#[source] Box<dyn std::error::Error + Send + Sync>),
}

pub trait ApiKeyStore: Send + Sync {
    fn api_key(&self, service: &KeychainService) -> impl Future<Output = Result<ApiKey, SecretReadError>> + Send;
}

#[derive(Debug, thiserror::Error)]
pub enum ConfigurationError {
    #[error("the configuration file could not be read")]
    Unreadable(#[source] Box<dyn std::error::Error + Send + Sync>),
    #[error("the configuration is invalid: {0}")]
    Invalid(String),
}

pub trait ConfigurationSource: Send + Sync {
    fn load(&self) -> impl Future<Output = Result<Configuration, ConfigurationError>> + Send;
}
