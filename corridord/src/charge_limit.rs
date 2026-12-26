use std::{
    fs,
    io::{self, Write},
    path::Path,
};

pub fn apply(power_supplies: &Path, limit: u8) {
    let supplies = match fs::read_dir(power_supplies) {
        Ok(supplies) => supplies,
        Err(error) if error.kind() == io::ErrorKind::NotFound => return,
        Err(error) => {
            eprintln!("{}: {error}", power_supplies.display());
            return;
        }
    };
    let value = format!("{limit}\n");
    for supply in supplies.flatten() {
        let threshold = supply.path().join("charge_control_end_threshold");
        let result = fs::OpenOptions::new()
            .write(true)
            .truncate(true)
            .open(&threshold)
            .and_then(|mut file| file.write_all(value.as_bytes()));
        if let Err(error) = result
            && error.kind() != io::ErrorKind::NotFound
        {
            eprintln!("{}: {error}", threshold.display());
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn writes_limit_only_to_supported_power_supplies() {
        let power_supplies = std::env::temp_dir().join(format!("corridord-charge-limit-{}", std::process::id()));
        for name in ["AC", "BAT0", "BAT1"] {
            fs::create_dir_all(power_supplies.join(name)).unwrap();
        }
        let batteries = ["BAT0", "BAT1"].map(|name| power_supplies.join(name).join("charge_control_end_threshold"));
        for threshold in &batteries {
            fs::write(threshold, "100\n").unwrap();
        }
        apply(&power_supplies, 75);
        let values = batteries.map(|threshold| fs::read_to_string(threshold).unwrap());
        let created = power_supplies.join("AC/charge_control_end_threshold").exists();
        fs::remove_dir_all(&power_supplies).unwrap();
        assert_eq!(values, ["75\n", "75\n"]);
        assert!(!created);
    }
}
