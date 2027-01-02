//! Outbound adapter reading `ratebook.toml`.

use std::path::PathBuf;

use ratebook_domain::{BaseUrl, Configuration, Currency, KeychainService, SupportedCurrencies, TimeoutSeconds};
use ratebook_ports::{ConfigurationError, ConfigurationSource};

/// File DTO: shape and value types only.
#[derive(Debug, serde::Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ConfigFileDto {
    pub base_url: String,
    pub timeout_seconds: u8,
    pub supported_currencies: Vec<String>,
    pub keychain_service: String,
}

impl TryFrom<ConfigFileDto> for Configuration {
    type Error = ConfigurationError;

    fn try_from(dto: ConfigFileDto) -> Result<Self, Self::Error> {
        let invalid = |error: ratebook_domain::InvalidValue| ConfigurationError::Invalid(error.to_string());
        let supported = dto
            .supported_currencies
            .iter()
            .map(|code| Currency::new(code))
            .collect::<Result<Vec<_>, _>>()
            .map_err(invalid)?;
        Ok(Self {
            base_url: BaseUrl::new(&dto.base_url).map_err(invalid)?,
            timeout: TimeoutSeconds::new(dto.timeout_seconds).map_err(invalid)?,
            supported: SupportedCurrencies::new(supported).map_err(invalid)?,
            keychain_service: KeychainService::new(&dto.keychain_service).map_err(invalid)?,
        })
    }
}

pub fn parse(text: &str) -> Result<Configuration, ConfigurationError> {
    let dto: ConfigFileDto = toml::from_str(text).map_err(|error| ConfigurationError::Invalid(error.to_string()))?;
    Configuration::try_from(dto)
}

pub struct TomlFile {
    pub path: PathBuf,
}

impl ConfigurationSource for TomlFile {
    async fn load(&self) -> Result<Configuration, ConfigurationError> {
        let text = tokio::fs::read_to_string(&self.path)
            .await
            .map_err(|error| ConfigurationError::Unreadable(Box::new(error)))?;
        parse(&text)
    }
}
