# Save arbitrary variables so that values can be kept across restarts.
#
# Copyright (C) 2020 Dushyant Ahuja <dusht.ahuja@gmail.com>
# Copyright (C) 2016-2020  Kevin O'Connor <kevin@koconnor.net>
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import os, logging, ast, configparser, stat, threading
if __package__ == "extras":
    import atomic_file
else:
    from .. import atomic_file

class SaveVariables:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.filename = os.path.expanduser(config.get('filename'))
        self.allVariables = {}
        self._save_lock = threading.Lock()
        try:
            self.loadVariables()
        except self.printer.command_error as e:
            raise config.error(str(e))
        gcode = self.printer.lookup_object('gcode')
        gcode.register_command('SAVE_VARIABLE', self.cmd_SAVE_VARIABLE,
                               desc=self.cmd_SAVE_VARIABLE_help)
    def loadVariables(self):
        allvars = {}
        varfile = configparser.ConfigParser(interpolation=None)
        try:
            try:
                fd = os.open(self.filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            except FileNotFoundError:
                pass
            else:
                with os.fdopen(fd) as source:
                    if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                        raise OSError("Variable file must be a regular file")
                    varfile.read_file(source)
            if varfile.has_section('Variables'):
                for name, val in varfile.items('Variables'):
                    allvars[name] = ast.literal_eval(val)
        except:
            msg = "Unable to parse existing variable file"
            logging.exception(msg)
            raise self.printer.command_error(msg)
        self.allVariables = allvars
    cmd_SAVE_VARIABLE_help = "Save arbitrary variables to disk"
    def cmd_SAVE_VARIABLE(self, gcmd):
        if not self._save_lock.acquire(blocking=False):
            raise gcmd.error("Another SAVE_VARIABLE is in progress")
        try:
            self._save(gcmd)
        finally:
            self._save_lock.release()

    def _save(self, gcmd):
        varname = gcmd.get('VARIABLE')
        if not varname or varname.lower() != varname or any(
                token in varname for token in "\r\n=:[#;") or varname.strip() != varname:
            raise gcmd.error("Invalid lower-case VARIABLE name")
        value = gcmd.get('VALUE')
        try:
            value = ast.literal_eval(value)
            ast.literal_eval(repr(value))
        except (ValueError, SyntaxError):
            raise gcmd.error("Unable to parse '%s' as a literal" % (value,))
        newvars = dict(self.allVariables)
        newvars[varname] = value
        # Write file
        varfile = configparser.ConfigParser(interpolation=None)
        varfile.add_section('Variables')
        for name, val in sorted(newvars.items()):
            varfile.set('Variables', name, repr(val))
        try:
            atomic_file.replace_text(self.filename, varfile.write)
        except atomic_file.DurabilityUncertain as exc:
            self.allVariables = newvars
            raise gcmd.error(str(exc))
        except OSError:
            msg = "Unable to save variable"
            logging.exception(msg)
            raise gcmd.error(msg)
        self.allVariables = newvars
    def get_status(self, eventtime):
        return {'variables': self.allVariables}

def load_config(config):
    return SaveVariables(config)
