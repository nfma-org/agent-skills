use ratebook_adapters::Http;
use ratebook_app::App;
use ratebook_domain::ConversionRequest;

#[tokio::main]
async fn main() {
    let text = std::fs::read_to_string("ratebook.toml").unwrap();
    let config: toml::Table = toml::from_str(&text).unwrap();
    let output = std::process::Command::new("security")
        .args(["find-generic-password", "-w", "-s", "ratebook"]).output().unwrap();
    let key = String::from_utf8(output.stdout).unwrap().trim().to_owned();
    let args: Vec<String> = std::env::args().collect();
    let request = ConversionRequest { amount: args[2].parse().unwrap(), from: args[3].clone(), to: args[4].clone() };
    let base = config["base_url"].as_str().unwrap().to_owned();
    let app = App { rates: Http { client: reqwest::Client::new(), base, key }, supported: vec![] };
    if !app.supported.is_empty() && !app.supported.contains(&request.from) { return; }
    println!("{:?}", app.convert(request).await);
}
