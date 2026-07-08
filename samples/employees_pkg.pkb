CREATE OR REPLACE PACKAGE BODY employees_pkg AS

    FUNCTION get_full_name(p_emp_id IN NUMBER) RETURN VARCHAR2 IS
        v_first employees.first_name%TYPE;
        v_last  employees.last_name%TYPE;
    BEGIN
        SELECT first_name, last_name
          INTO v_first, v_last
          FROM employees
         WHERE employee_id = p_emp_id;
        RETURN v_first || ' ' || v_last;
    END get_full_name;

    PROCEDURE give_raise(p_emp_id IN NUMBER, p_pct IN NUMBER) IS
        v_name VARCHAR2(200);
    BEGIN
        v_name := get_full_name(p_emp_id);
        UPDATE employees
           SET salary = salary * (1 + p_pct / 100)
         WHERE employee_id = p_emp_id;
        log_change('RAISE', v_name);
        COMMIT;
    END give_raise;

END employees_pkg;
/
