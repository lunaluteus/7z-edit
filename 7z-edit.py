import os
import sys
import shutil
import tempfile
import subprocess
from errno import EXDEV
from getpass import getpass
from pathlib import Path
import argparse

class SZEditException(Exception):
    def __init__(self, message, details = None):
        self.message = message
        self.details = details
    def __str__(self):
        # add indentation before all lines of details
        text = "[7z-edit] [Exception] "
        text += str(self.message)
        if self.details:
            text += " Details:\n"
            text += "".join(["  " + line + "\n" for line in str(self.details).split("\n")])
            text = text[:-1] if text[-1] == "\n" else text # remove the last newline character if exists
        return text

def szedit_print(*args, **kwargs):
    print("[7z-edit]", *args, **kwargs)
def szedit_input(prompt):
    return input("[7z-edit] " + prompt)
def szedit_getpass(prompt):
    return getpass("[7z-edit] " + prompt)

def check_executable(executable):
    try:
        subprocess.run([executable, "-h"], capture_output=True, check=True)
    except Exception as e:
        raise SZEditException(f"{executable} is not installed or not in the PATH.", e)

def run_7z(command, log, failure_message):
    try:
        subprocess.run(command, check=True, stdout=log, stderr=log)
    except subprocess.CalledProcessError as e:
        # The exception's command includes the archive password.
        raise SZEditException(failure_message, f"7-Zip exited with status {e.returncode}.") from None
    except Exception as e:
        raise SZEditException(failure_message, e)

def same_file_or_path(first, second):
    try:
        return os.path.samefile(first, second)
    except FileNotFoundError:
        return os.path.normcase(os.path.realpath(first)) == os.path.normcase(os.path.realpath(second))

def archive_revision(filename):
    try:
        stat = os.stat(filename)
    except FileNotFoundError:
        return None
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns

def archive_permissions(filename, fallback=None):
    if os.name == "posix":
        try:
            return os.stat(filename).st_mode & 0o777
        except FileNotFoundError:
            pass
    return fallback

def save_archive(source, destination, check_destination, input_mode):
    check_destination()
    destination_mode = archive_permissions(destination, fallback=input_mode)

    if destination_mode is not None:
        source_mode = os.stat(source).st_mode & 0o777
        os.chmod(source, destination_mode)

    try:
        os.replace(source, destination)
        return
    except OSError as error:
        if error.errno != EXDEV:
            raise
        if destination_mode is not None:
            # Keep the temporary source readable while copying it.
            os.chmod(source, source_mode)

    # Stage the copy on the destination filesystem before replacing the archive.
    destination_dir = os.path.dirname(destination) or "."
    with tempfile.TemporaryDirectory(dir=destination_dir) as staging_dir:
        staged_archive = os.path.join(staging_dir, "archive")
        shutil.copy2(source, staged_archive)
        if destination_mode is not None:
            os.chmod(staged_archive, destination_mode)
        check_destination()
        os.replace(staged_archive, destination)

def cleanup(*args):
    for temp_folder in args:
        if temp_folder and os.path.exists(temp_folder):
            shutil.rmtree(temp_folder)
            szedit_print(f"Successfully cleaned up the temporary folder {temp_folder}.")

def try_open_explorer(path):
    try:
        if os.name == 'nt':  # Windows
            subprocess.run(["explorer", path])
        elif os.name == 'posix':  # macOS or Linux
            if sys.platform == 'darwin':  # macOS
                subprocess.run(["open", path])
            else:  # Linux
                subprocess.run(["xdg-open", path])
        else:
            raise Exception("Unsupported OS.")
    except Exception as e:
        print(SZEditException(f"Failed to open the temporary folder. Please open it manually.", e))

def main():

    # --- Setup argument parser ---=
    parser = argparse.ArgumentParser(
        prog="7z-edit",
        description="Edit or create a compressed file.",
        exit_on_error=False)
    parser.add_argument("filename", help="Path to the file to edit. Non-existent file will be created.")
    parser.add_argument("-l", "--log", nargs="?", const="7z-edit.log", help="Path to the log file. Disabled by default.")
    
    # --- Parse arguments ---
    try:
        args = parser.parse_args()
        input_file = args.filename
        output_file = args.filename
        log_file = args.log
    except Exception as e:
        print(SZEditException("Error parsing arguments.", e))
        sys.exit(1)
    
    try:
        # --- Find the installed 7-Zip executable ---
        executable = shutil.which("7z") or shutil.which("7zz")
        if executable is None:
            raise SZEditException("7-Zip is not installed or not in the PATH (looked for 7z and 7zz).")
        check_executable(executable)
    except Exception as e:
        print(e)
        sys.exit(1)

    # --- Main process ---
    temp_input_folder = None
    temp_output_folder = None
    f = None
    try:
        if log_file and same_file_or_path(input_file, log_file):
            raise SZEditException("Choose a log path distinct from the input archive.")

        # --- Create a temporary folder ---
        temp_input_folder = tempfile.mkdtemp()
        temp_output_folder = tempfile.mkdtemp()
        
        # --- handle log file ---
        f = open(log_file or os.devnull, "a")

        # --- Decompress the input file ---
        password = ""
        input_revision = archive_revision(input_file)
        input_mode = archive_permissions(input_file) if input_revision is not None else None
        if input_revision is not None:
            password = szedit_getpass("Enter the password for decryption and encryption (leave blank if none): ")
            unzip_command = [executable, "x", "-y", f"-p{password}", f"-o{temp_input_folder}", "--", input_file]
            run_7z(unzip_command, f, "Decompression failed. Check your password or the file integrity.")
            szedit_print("Decompression complete.")
        else:    
            szedit_print("Input file does not exist. Initialize with an empty folder.")
    
        # --- Try open the folder in file explorer ---
        szedit_print(f"Please edit the files in the temporary folder {temp_input_folder}...")
        try_open_explorer(temp_input_folder)
    
        def check_destination():
            if same_file_or_path(input_file, output_file) and archive_revision(input_file) != input_revision:
                raise SZEditException("The input archive changed during editing. Choose a different output path.")

        # --- Wait for user to finish editing ---
        while True:
            szedit_print("Enter 'wq' to save and exit, 'q' to exit without saving, 'p' to reset the password, 'mv' to rename")
            user_input = szedit_input(":").strip().lower()

            # --- Save and exit ---
            if user_input == 'wq':
                try:
                    destination = Path(output_file).resolve()
                    if any(
                        destination.is_relative_to(Path(folder).resolve())
                        for folder in (temp_input_folder, temp_output_folder)
                    ):
                        raise SZEditException("Choose a destination outside the temporary folders.")
                    if destination.is_dir():
                        raise SZEditException("Choose a file path for the output archive, including its filename.")
                    if log_file and same_file_or_path(output_file, log_file):
                        szedit_print("Choose an archive destination distinct from the log file.")
                        continue
                    # Each attempt starts with a fresh archive, even after a partial write.
                    with tempfile.TemporaryDirectory(dir=temp_output_folder) as attempt_dir:
                        temp_output_file = os.path.join(attempt_dir, os.path.basename(output_file))
                        szedit_print(f"Compressing the updated files into a temporary file {temp_output_file}...")
                        # Keep the exact archive name even when it has no extension.
                        zip_command = [executable, "a", temp_output_file, f"{temp_input_folder}/*", "-sae"]
                        if password: zip_command.insert(2, f"-p{password}")
                        run_7z(zip_command, f, "Compression failed.")

                        szedit_print(f"Moving {temp_output_file} to {output_file}...")
                        save_archive(temp_output_file, output_file, check_destination, input_mode)
                except (OSError, SZEditException) as error:
                    szedit_print(f"Save failed. {error}")
                    szedit_print("Your edits are still available. Change the destination or try saving again.")
                    continue

                szedit_print(f"Process complete. The updated file is {output_file}.")

                # A different path spelling can still point to the saved archive.
                if os.path.exists(input_file):
                    try:
                        if not os.path.samefile(input_file, output_file):
                            if archive_revision(input_file) == input_revision:
                                os.remove(input_file)
                                szedit_print(f"Deleted the original input file {input_file}.")
                            else:
                                szedit_print(f"Kept the changed input archive {input_file}.")
                    except OSError as e:
                        szedit_print(f"Warning: Failed to delete the input file {input_file}. {e}")
                
                break

            # --- Exit without saving ---
            elif user_input == 'q':
                szedit_print("Exiting without saving.")
                break

            # --- Reset password ---
            elif user_input == 'p':
                password_new = szedit_getpass("Enter the new password (leave blank to remove the password): ")
                password_confirm = szedit_getpass("Enter the new password again: ")
                if password_new == password_confirm:
                    password = password_new
                    szedit_print("The password has been reset.")
                else:
                    szedit_print("New passwords do not match. The password has not been reset. Please try again.")

            # --- Change the output file name ---
            elif user_input == 'mv':
                new_output_file = szedit_input(f"Enter the new output file path (current: {output_file}): ")
                if new_output_file:
                    output_file = new_output_file
                    szedit_print(f"The output file has been changed to {output_file}.")
                else:
                    szedit_print("Output file unchanged.")

            # --- Invalid input ---
            else:
                szedit_print("Invalid input. Please try again.")
    
    except Exception as e:
        print(e)
        sys.exit(1)
    finally:
        if f: f.close()
        cleanup(temp_input_folder, temp_output_folder)
        if log_file and f is not None: szedit_print(f"Log saved at {log_file}")

if __name__ == "__main__":
    main()
