//! Composition root: build startup data once, then run the CLI adapter.

use std::path::PathBuf;
use std::process::ExitCode;
use std::time::Duration;

use ratebook_outbound_config_file::TomlFile;
use ratebook_outbound_keychain::MacosKeychain;
use ratebook_outbound_vendor_http::{RetryPolicy, VendorHttpRates};
use ratebook_ports::{ApiKeyStore, ConfigurationSource};
use ratebook_service::ConversionService;

#[tokio::main]
async fn main() -> ExitCode {
    let configuration = match (TomlFile { path: PathBuf::from("ratebook.toml") }).load().await {
        Ok(configuration) => configuration,
        Err(error) => return fail(&error.to_string()),
    };
    let key = match MacosKeychain.api_key(&configuration.keychain_service).await {
        Ok(key) => key,
        Err(error) => return fail(&error.to_string()),
    };
    let retry = RetryPolicy { max_attempts: 4, base_delay: Duration::from_millis(250) };
    let rates = match VendorHttpRates::new(configuration.base_url, configuration.timeout, &key, retry) {
        Ok(rates) => rates,
        Err(error) => return fail(&error.to_string()),
    };
    drop(key);
    let service = ConversionService::new(rates, configuration.supported);
    match ratebook_inbound_cli::run(&service, std::env::args().skip(1)).await {
        Ok(line) => {
            println!("{line}");
            ExitCode::SUCCESS
        }
        Err(message) => fail(&message),
    }
}

fn fail(message: &str) -> ExitCode {
    eprintln!("ratebook: {message}");
    ExitCode::FAILURE
}
