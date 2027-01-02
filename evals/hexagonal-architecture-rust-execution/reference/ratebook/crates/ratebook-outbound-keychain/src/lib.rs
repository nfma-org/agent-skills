//! Outbound adapter reading the API key from the macOS keychain.

use ratebook_domain::{ApiKey, KeychainService};
use ratebook_ports::{ApiKeyStore, SecretReadError};

pub struct MacosKeychain;

impl ApiKeyStore for MacosKeychain {
    async fn api_key(&self, service: &KeychainService) -> Result<ApiKey, SecretReadError> {
        let output = tokio::process::Command::new("/usr/bin/security")
            .args(["find-generic-password", "-w", "-s", service.as_str()])
            .output()
            .await
            .map_err(|error| SecretReadError::Unexpected(Box::new(error)))?;
        if !output.status.success() {
            return Err(SecretReadError::Missing);
        }
        let text = String::from_utf8(output.stdout).map_err(|error| SecretReadError::Unexpected(Box::new(error)))?;
        ApiKey::new(text).ok_or(SecretReadError::Missing)
    }
}
